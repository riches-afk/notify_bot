from dataclasses import replace
from pathlib import Path
from time import CLOCK_BOOTTIME, clock_gettime_ns
from unittest.mock import patch

from relay_engine.application.operations import (
    initialize_database,
    make_backup,
    read_database_status,
    read_queue,
    read_status,
)
from relay_engine.contracts.observability import RuntimePublisher
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.runtime_status import (
    RuntimePhase,
    RuntimeSnapshot,
    RuntimeStateError,
    TelemetrySample,
)
from relay_engine.infrastructure.runtime_identity import database_identity
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.infrastructure.delivery_fixture import intent
from tests.infrastructure.polling_storage_fixture import PollingStorageFixture


class OperationsFixture(PollingStorageFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.config_path = Path(self.directory) / "relay.yaml"
        self.write_config(self.path)
        pending, routed, dead = await self.ingest("pending", "routed", "dead")
        await self.storage.inbox.complete_routing(routed.id, tuple(
            intent(status) for status in ("pending", "sending", "retry", "succeeded", "dead")
        ))
        self.sql(f"""UPDATE incoming_events SET id='routing', received_at_ms=300,
                route_next_attempt_at_ms=9000000000000 WHERE id='{pending.id}';
            UPDATE incoming_events SET status='dead' WHERE id='{dead.id}';
            UPDATE incoming_events SET payload_json='operations-private-canary';
            UPDATE deliveries SET id=target_id, status=target_id, created_at_ms=100,
                next_attempt_at_ms=9000000000000, content_json='operations-private-canary',
                destination_json='operations-private-canary';
            INSERT INTO dead_letters VALUES ('routing-letter','routing','{dead.id}',
                'processor_failed','operations-private-canary',1,NULL,0,'open');
            INSERT INTO dead_letters VALUES ('delivery-letter','delivery','dead',
                'send_unknown','operations-private-canary',1,NULL,0,'open');""")

    def write_config(self, database: Path) -> None:
        self.config_path.write_text(f"""schema_version: 1
storage: {{sqlite_path: '{database}'}}
sources:
  - id: feed
    plugin: unavailable-source
    options: {{private: '${{ENV:OPERATIONS_MISSING_SOURCE}}'}}
clients:
  - {{id: client, plugin: unavailable-client}}
targets:
  - id: target
    client_id: client
    destination: {{url_env: OPERATIONS_MISSING_DESTINATION}}
routes:
  - id: route
    source_ids: [feed]
    processors: [{{plugin: unavailable-processor}}]
    target_ids: [target]
""", encoding="utf-8")

    async def runtime_sample(self, owner: RuntimePublisher) -> RuntimeSnapshot:
        return RuntimeSnapshot(
            1, owner.run_id, owner.identity, await database_identity(self.path),
            "a" * 64, "running", 7, clock_gettime_ns(CLOCK_BOOTTIME),
            TelemetrySample(6, (), ()),
        )


class OperationsFacadeTests(OperationsFixture):
    async def test_reads_recorded_database_when_configuration_has_been_deleted(self) -> None:
        """Given a recorded DB; When YAML disappears; Then cold reads retain the DB binding."""
        self.config_path.unlink()

        with (patch('relay_engine.application.operations.read_operation_settings',
                    side_effect=AssertionError('configuration read')),
              patch('relay_engine.infrastructure.secrets.SecretResolver.get',
                    side_effect=AssertionError('secret read'))):
            report = await read_database_status(self.path)

        self.assertEqual(report.database.pending_events, 1)
        self.assertFalse(report.healthy)

    async def test_reads_durable_gauges_when_plugins_and_secrets_are_unavailable(self) -> None:
        """Given base-only config and all states; When reading status; Then count durable work."""
        with patch("relay_engine.application.operations.time_ns", return_value=123_000_000):
            report = await read_status(self.config_path)

        sample = report.database
        self.assertEqual((sample.pending_events, sample.routed_events, sample.dead_events),
                         (1, 1, 1))
        self.assertEqual((sample.pending_deliveries, sample.sending_deliveries,
                          sample.retry_deliveries, sample.succeeded_deliveries,
                          sample.dead_deliveries), (1, 1, 1, 1, 1))
        self.assertEqual((sample.open_routing_dlq, sample.open_delivery_dlq,
                          sample.oldest_pending_at_ms), (1, 1, 100))
        self.assertEqual(sample.as_of_ms, 123)
        self.assertNotEqual(sample.footprint.sampled_at_ms, sample.as_of_ms)
        self.assertEqual(sample.footprint.provenance, "filesystem")
        self.assertEqual((report.runtime, report.healthy), (None, False))

    async def test_filters_before_limit_when_reading_mixed_future_queue(self) -> None:
        """Given future routing/deliveries; When filtered and bounded; Then retain global order."""
        items = await read_queue(self.config_path, limit=2, status="pending")

        self.assertEqual(tuple((item.kind, item.id, item.status) for item in items), (
            ("delivery", "pending", "pending"), ("routing", "routing", "pending"),
        ))

    async def test_uses_inclusive_boottime_age_when_live_provenance_is_verified(self) -> None:
        """Given a real owner and fixed clock; When checking freshness; Then accept 0..15s only."""
        async with open_runtime_owner(self.path) as owner:
            sample = await self.runtime_sample(owner)
            for age, healthy in ((-1, False), (0, True), (15_000_000_000, True),
                                 (15_000_000_001, False)):
                with self.subTest(age=age):
                    await owner.publish(sample)
                    with patch("relay_engine.application.operations.clock_gettime_ns",
                               return_value=sample.sampled_boottime_ns + age):
                        report = await read_status(self.config_path)

                    self.assertEqual(report.runtime, sample)
                    self.assertEqual(report.healthy, healthy)
                    self.assertEqual(report.database.pending_events, 1)

    async def test_reports_unhealthy_when_live_owner_is_not_running(self) -> None:
        """Given valid fresh nonrunning observations; When sampled; Then keep gauges, not health."""
        async with open_runtime_owner(self.path) as owner:
            sample = await self.runtime_sample(owner)
            phases: tuple[RuntimePhase, ...] = ("starting", "stopping", "failed", "stopped")
            for phase in phases:
                with self.subTest(phase=phase):
                    await owner.publish(replace(sample, phase=phase))

                    report = await read_status(self.config_path)

                    self.assertFalse(report.healthy)
                    self.assertEqual(report.database.pending_events, 1)

    async def test_keeps_gauges_when_sidecar_bytes_are_invalid(self) -> None:
        """Given invalid sidecar bytes; When reading status; Then ignore only the sidecar."""
        async with open_runtime_owner(self.path) as owner:
            await owner.publish(await self.runtime_sample(owner))
            sidecar = self.path.parent / f".{self.path.name}.runtime" / "snapshot.json"
            sidecar.write_bytes(b"operations-private-canary")

            report = await read_status(self.config_path)

        self.assertEqual((report.runtime, report.healthy), (None, False))
        self.assertEqual(report.database.pending_events, 1)

    async def test_requires_database_probe_when_snapshot_and_counts_are_valid(self) -> None:
        """Given a fresh running owner but missing attempts table; When read; Then fail storage."""
        async with open_runtime_owner(self.path) as owner:
            await owner.publish(await self.runtime_sample(owner))
            self.sql("DROP TABLE delivery_attempts")

            with self.assertRaises(StorageError):
                await read_status(self.config_path)

    async def test_refuses_migration_when_another_owner_holds_the_database(self) -> None:
        """Given an active owner; When explicitly migrating; Then refuse before SQLite changes."""
        before = self.rows("SELECT * FROM schema_migrations")
        async with open_runtime_owner(self.path):
            with self.assertRaises(RuntimeStateError) as raised:
                await initialize_database(self.config_path)

        self.assertEqual(raised.exception.category, "ownership")
        self.assertEqual(self.rows("SELECT * FROM schema_migrations"), before)

    async def test_allows_backup_when_a_runtime_owner_is_active(self) -> None:
        """Given live WAL and an active owner; When backing up; Then copy committed durable rows."""
        destination = self.path.parent / "backup.db"
        async with open_runtime_owner(self.path):
            await make_backup(self.config_path, destination=destination)

        self.write_config(destination)
        report = await read_status(self.config_path)
        self.assertEqual((report.database.pending_events, report.database.retry_deliveries), (1, 1))

    async def test_creates_storage_when_explicit_migration_is_requested(self) -> None:
        """Given an absent database; When explicitly migrating; Then create a readable schema."""
        destination = self.path.parent / "new.db"
        self.write_config(destination)

        await initialize_database(self.config_path)

        report = await read_status(self.config_path)
        self.assertEqual(report.database.pending_events + report.database.pending_deliveries, 0)
        self.assertFalse(report.healthy)
