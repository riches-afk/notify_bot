import asyncio
import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Final

from pydantic import TypeAdapter

from relay_engine.domain.operations import QueueItem, StatusReport
from relay_engine.domain.runtime_status import RuntimeSnapshot
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.unit.test_operations_cli import CANARY, COLD_LAUNCH, MISSING_SECRETS, ROOT
from tests.unit.test_operations_facade import OperationsFixture

STATUS: Final = TypeAdapter(StatusReport)
QUEUE: Final = TypeAdapter(tuple[QueueItem, ...])


class OperationsCliResultTests(OperationsFixture):
    async def invoke(self, *arguments: str) -> tuple[int | None, str, str]:
        environment = {key: value for key, value in os.environ.items()
                       if key not in {*MISSING_SECRETS, "OPERATIONS_EXPECTED_LIMIT"}}
        environment.update(PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1")
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", COLD_LAUNCH, *arguments, "-c", str(self.config_path),
            cwd=self.directory, env=environment,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        output, error = stdout.decode(), stderr.decode()
        for forbidden in (CANARY, *MISSING_SECRETS, "Traceback", str(self.path),
                          "payload", "destination", "url_env", "Authorization"):
            self.assertNotIn(forbidden, output + error)
        return process.returncode, output, error

    def protected_bytes(self) -> tuple[bytes, bytes]:
        return self.path.read_bytes(), Path(f"{self.path}-wal").read_bytes()

    async def test_reports_durable_status_when_no_runtime_has_published(self) -> None:
        """Given live WAL; When cold status runs; Then return safe gauges without writes."""
        before = self.protected_bytes()

        code, output, error = await self.invoke("status")

        self.assertEqual((code, error), (0, ""))
        report = STATUS.validate_json(output)
        self.assertEqual((report.database.pending_events, report.database.routed_events,
                          report.database.dead_events), (1, 1, 1))
        self.assertEqual((report.database.pending_deliveries, report.database.sending_deliveries,
                          report.database.retry_deliveries, report.database.succeeded_deliveries,
                          report.database.dead_deliveries), (1, 1, 1, 1, 1))
        self.assertEqual((report.database.open_routing_dlq, report.database.open_delivery_dlq,
                          report.database.oldest_pending_at_ms), (1, 1, 100))
        self.assertEqual((report.runtime, report.healthy), (None, False))
        self.assertEqual(self.protected_bytes(), before)
        self.assertFalse((self.path.parent / f".{self.path.name}.runtime").exists())

    async def test_reads_cwd_relative_database_when_config_is_in_another_directory(self) -> None:
        """Given nested config and CWD-relative DB; When inspecting; Then select CWD, not config."""
        nested = self.path.parent / "configuration"
        nested.mkdir()
        self.config_path = nested / "relay.yaml"
        self.write_config(Path(self.path.name))

        code, output, error = await self.invoke("status")

        self.assertEqual((code, error), (0, ""))
        self.assertEqual(STATUS.validate_json(output).database.pending_events, 1)
        self.assertEqual(set(nested.iterdir()), {self.config_path})

    async def test_reports_healthy_when_real_owner_publishes_fresh_running_state(self) -> None:
        """Given a live publisher; When health runs cold; Then return healthy exit 0."""
        async with open_runtime_owner(self.path) as owner:
            snapshot = await self.runtime_sample(owner)
            await owner.publish(snapshot)

            code, output, error = await self.invoke("health")

        self.assertEqual((code, error), (0, ""))
        report = STATUS.validate_json(output)
        self.assertEqual(report.runtime, snapshot)
        self.assertTrue(report.healthy)

    async def test_returns_unhealthy_when_sidecar_is_stale_nonrunning_invalid_or_mismatched(
        self,
    ) -> None:
        """Given unusable live observations; When health runs; Then exit 1 but retain DB gauges."""
        async with open_runtime_owner(self.path) as owner:
            snapshot = await self.runtime_sample(owner)
            sidecar = self.path.parent / f".{self.path.name}.runtime" / "snapshot.json"
            stale = replace(snapshot, sampled_boottime_ns=0)
            stopping = replace(snapshot, phase="stopping")
            mismatch = replace(snapshot, identity=replace(
                snapshot.identity, start_ticks=snapshot.identity.start_ticks + 1,
            ))
            for state in (stale, stopping, mismatch, None):
                with self.subTest(state=state):
                    await owner.publish(snapshot)
                    if state is None:
                        sidecar.write_bytes(b"operations-private-canary")
                    else:
                        sidecar.write_bytes(TypeAdapter(RuntimeSnapshot).dump_json(state))

                    code, output, error = await self.invoke("health")

                    self.assertEqual((code, error), (1, ""))
                    report = STATUS.validate_json(output)
                    self.assertFalse(report.healthy)
                    self.assertEqual(report.database.pending_events, 1)

    async def test_lists_queue_when_future_work_is_filtered_before_limit(self) -> None:
        """Given future work; When listing status filters; Then bound globally ordered rows."""
        before = self.protected_bytes()
        for arguments, expected in (
            (("--limit", "2"), ("pending", "retry")),
            (("--status", "pending", "--limit", "2"), ("pending", "routing")),
            (("--status", "sending", "--limit", "1"), ("sending",)),
            (("--status", "retry"), ("retry",)),
        ):
            with self.subTest(arguments=arguments):
                code, output, error = await self.invoke("queue", "list", *arguments)

                self.assertEqual((code, error), (0, ""))
                self.assertEqual(tuple(item.id for item in QUEUE.validate_json(output)), expected)
        self.assertEqual(self.protected_bytes(), before)

    async def test_backs_up_committed_contents_when_runtime_owner_is_active(self) -> None:
        """Given active ownership and WAL; When backup runs; Then copy data without ownership."""
        destination = self.path.parent / f"{CANARY}-backup.db"
        expected = self.rows("SELECT id,status FROM deliveries ORDER BY id")
        before = self.protected_bytes()
        async with open_runtime_owner(self.path):
            code, output, error = await self.invoke("db", "backup", "--output", str(destination))

        self.assertEqual((code, error), (0, ""))
        self.assertEqual(TypeAdapter(dict[str, str]).validate_json(output), {"result": "completed"})
        with closing(sqlite3.connect(destination)) as connection:
            self.assertEqual(tuple(connection.execute(
                "SELECT id,status FROM deliveries ORDER BY id",
            )), expected)
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        self.assertEqual(self.protected_bytes(), before)

    async def test_refuses_backup_when_destination_already_exists(self) -> None:
        """Given an existing output; When backup runs; Then safely refuse without overwriting."""
        destination = self.path.parent / f"{CANARY}-backup.db"
        destination.write_bytes(b"existing-private-backup")

        code, output, error = await self.invoke("db", "backup", "--output", str(destination))

        self.assertEqual((code, output), (1, ""))
        self.assertTrue(error)
        self.assertEqual(destination.read_bytes(), b"existing-private-backup")

    async def test_initializes_only_when_explicit_migrate_is_requested(self) -> None:
        """Given no DB and unknown plugins; When migrate runs cold; Then create schema."""
        destination = self.path.parent / f"{CANARY}-new.db"
        self.write_config(destination)

        code, output, error = await self.invoke("db", "migrate")

        self.assertEqual((code, error), (0, ""))
        self.assertEqual(TypeAdapter(dict[str, str]).validate_json(output), {"result": "completed"})
        with closing(sqlite3.connect(destination)) as connection:
            self.assertEqual(connection.execute("SELECT version FROM schema_migrations").fetchall(),
                             [(1,)])
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM incoming_events").fetchone(),
                             (0,))

    async def test_refuses_migration_when_a_live_owner_holds_the_database(self) -> None:
        """Given live Runtime ownership; When migrate runs; Then fail safely with no DB writes."""
        before = self.protected_bytes()
        async with open_runtime_owner(self.path):
            code, output, error = await self.invoke("db", "migrate")

        self.assertEqual((code, output), (1, ""))
        self.assertIn("ownership", error)
        self.assertEqual(self.protected_bytes(), before)

    async def test_refuses_existing_schema_when_database_version_is_incompatible(self) -> None:
        """Given unknown schema; When reading/backing up; Then fail safely without writes."""
        self.sql("UPDATE schema_migrations SET version=99")
        before = self.protected_bytes()
        destination = self.path.parent / "backup.db"
        commands = (("status",), ("health",), ("queue", "list"),
                    ("db", "backup", "--output", str(destination)))
        for arguments in commands:
            with self.subTest(arguments=arguments):
                code, output, error = await self.invoke(*arguments)

                self.assertEqual((code, output), (1, ""))
                self.assertIn("schema", error)
        self.assertEqual(self.protected_bytes(), before)
        self.assertFalse(destination.exists())

    async def test_rejects_queue_filter_when_status_is_not_active_work(self) -> None:
        """Given unsupported status; When parsing queue; Then return usage exit 2 without writes."""
        before = self.protected_bytes()

        code, output, error = await self.invoke("queue", "list", "--status", "succeeded")

        self.assertEqual((code, output), (2, ""))
        self.assertIn("--status", error)
        self.assertEqual(self.protected_bytes(), before)
