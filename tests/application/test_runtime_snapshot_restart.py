import os
from pathlib import Path
from typing import Final
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonContent, SourceBatch, SourceEvent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import ProcessorConfig
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, open_inbox
from tests.manual.phase7_acceptance_origins import read_origin_receipts
from tests.manual.phase7_control_fixture import control_fixture
from tests.manual.phase7_control_io import assert_checkpoints, identities, rows, wait_condition
from tests.manual.process_rss import audit_relay_origins
from tests.manual.receipt_ledger import ReceiptRow
from tests.manual.source_plugin import LoopbackHttpFactory

ROOT: Final = Path(__file__).resolve().parents[2]
RELAY_PATH: Final = Path(os.environ.get("PHASE7_RELAY_PATH", str(ROOT / "src"))).resolve()


class RuntimeSnapshotRestartTests(IsolatedAsyncioTestCase):
    async def test_preserves_historical_work_when_fresh_cli_uses_changed_rules(self) -> None:
        # Given an unrouted historical event committed through a now-closed public API session.
        audit_relay_origins(RELAY_PATH)
        async with control_fixture(RELAY_PATH) as fixture:
            config = fixture.read_config()
            route = config.routes[0]
            historical_route = route.model_copy(update={"processors": (
                *route.processors,
                ProcessorConfig(plugin="text_replace", options={"old": "-000", "new": "-100"}),
            )})
            fixture.write_config(config.model_copy(update={"routes": (historical_route,)}))
            registry = builtin_registry()
            registry.register("sources", "loopback_http", LoopbackHttpFactory())
            historical = parse_configuration(
                fixture.config.path.read_text(encoding="utf-8"), registry, fixture.environment,
            )
            async with open_inbox(SqliteSettings(fixture.database)) as repository:
                await repository.persist_snapshot(historical.snapshot)
                commit: BatchCommit[DedupPolicy] = BatchCommit(
                    "feed", SourceBatch(events=(SourceEvent(
                        external_id="http-00001",
                        content=JsonContent(value={"receipt": "http-00001"}),
                    ),)), historical.snapshot.config_hash, ExternalIdDedup(),
                )
                self.assertEqual(await repository.commit_batch(commit), 1)
                original, = await repository.list_due_events(2**62, 50)
            pending_identity = rows(fixture.database,
                "SELECT id, route_config_hash, payload_json FROM incoming_events")
            self.assertEqual(pending_identity, ((
                original.id, historical.snapshot.config_hash, original.model_dump_json(),
            ),))
            self.assertEqual(rows(fixture.database, "SELECT status FROM incoming_events"),
                             (("pending",),))
            self.assertEqual(rows(fixture.database, "SELECT id FROM deliveries"), ())
            self.assertEqual(fixture.ledger.rows(), ())
            self.assertEqual((fixture.config.http.request_count,
                              fixture.config.ws.producer.connections), (0, 0))

            current_route = historical_route.model_copy(update={
                "processors": (*route.processors, ProcessorConfig(
                    plugin="text_replace", options={"old": "-000", "new": "-200"},
                )),
                "target_ids": ("second",),
            })
            fixture.write_config(config.model_copy(update={"routes": (current_route,)}))
            current = parse_configuration(
                fixture.config.path.read_text(encoding="utf-8"), registry, fixture.environment,
            )
            self.assertNotEqual(current.snapshot.config_hash, historical.snapshot.config_hash)
            origin_path = fixture.config.path.parent / "restart-origins.json"
            fixture.environment["PHASE7_ORIGIN_RECEIPT"] = str(origin_path)

            # When a fresh real CLI drains old pending work and acquires new HTTPS/WSS inputs.
            async with fixture.running() as restarted:
                await wait_condition(restarted, lambda: rows(fixture.database,
                    "SELECT COUNT(*) FROM incoming_events WHERE status='routed'") == ((3,),)
                    and rows(fixture.database,
                        "SELECT COUNT(*) FROM deliveries WHERE status!='succeeded'") == ((0,),))
                durable_ids = identities(fixture.database)
                self.assertEqual(await fixture.stop(restarted), 0)

            # Then old IDs/bytes/hash survive, old siblings use old rules, and new inputs do not.
            self.assertEqual(rows(fixture.database,
                "SELECT id, route_config_hash, payload_json FROM incoming_events WHERE id=?",
                (original.id,)), pending_identity)
            self.assertEqual(rows(fixture.database,
                "SELECT source_id, external_id, dedup_key, route_config_hash, status "
                "FROM incoming_events ORDER BY source_id, external_id"), (
                    ("feed", "http-00000", "http-00000", current.snapshot.config_hash, "routed"),
                    ("feed", "http-00001", "http-00001", historical.snapshot.config_hash, "routed"),
                    ("stream", "ws-00000", "ws-00000", current.snapshot.config_hash, "routed"),
                ))
            self.assertEqual(rows(fixture.database,
                "SELECT e.source_id, e.external_id, d.target_id, "
                "json_extract(d.content_json, '$.text'), d.route_id, d.client_id "
                "FROM incoming_events e JOIN deliveries d ON d.event_id=e.id "
                "ORDER BY e.source_id, e.external_id, d.target_id"), (
                    ("feed", "http-00000", "second", "http-20000", "receipts", "notices"),
                    ("feed", "http-00001", "first", "http-10001", "receipts", "notices"),
                    ("feed", "http-00001", "second", "http-10001", "receipts", "notices"),
                    ("stream", "ws-00000", "second", "ws-20000", "receipts", "notices"),
                ), "historical/new rendering and target fanout")
            self.assertEqual(fixture.ledger.rows(), (
                ReceiptRow("http-10001", "first", 1), ReceiptRow("http-10001", "second", 1),
                ReceiptRow("http-20000", "second", 1), ReceiptRow("ws-20000", "second", 1),
            ))
            self.assertEqual(identities(fixture.database), durable_ids)
            self.assertEqual(len({item[0] for item in durable_ids}), 3)
            delivery_ids = {item[3] for item in durable_ids}
            self.assertEqual(len(delivery_ids), 4)
            attempts = rows(fixture.database,
                "SELECT delivery_id, attempt_no, outcome, error_code, finished_at_ms IS NOT NULL "
                "FROM delivery_attempts")
            self.assertEqual({item[0] for item in attempts}, delivery_ids)
            self.assertEqual([item[1:] for item in attempts], [(1, "success", None, 1)] * 4)
            self.assertEqual(rows(fixture.database,
                "SELECT COUNT(*) FROM incoming_events "
                "WHERE id=json_extract(payload_json, '$.id') "
                "AND route_config_hash=json_extract(payload_json, '$.route_config_hash')"), ((3,),))
            self.assertEqual(rows(fixture.database,
                "SELECT config_hash, rules_json FROM routing_snapshots ORDER BY config_hash"),
                tuple(sorted((
                    (historical.snapshot.config_hash, historical.snapshot.rules_json),
                    (current.snapshot.config_hash, current.snapshot.rules_json),
                ))))
            self.assertEqual(rows(fixture.database, "SELECT COUNT(*) FROM dead_letters"), ((0,),))
            assert_checkpoints(fixture.database)
            cold = await fixture.status(health=True)
            self.assertFalse(cold.healthy)
            self.assertIsNone(cold.runtime)
            self.assertEqual((cold.database.pending_events, cold.database.pending_deliveries,
                              cold.database.sending_deliveries, cold.database.retry_deliveries),
                             (0, 0, 0, 0))
            read_origin_receipts(origin_path, RELAY_PATH, restarted.pid)
