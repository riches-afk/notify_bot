import asyncio
import os
import sys
from dataclasses import asdict
from pathlib import Path
from time import time_ns
from typing import Literal
from unittest.mock import patch

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_operations import (
    _SqliteOperationsReader,
    open_operations_reader,
)
from tests.infrastructure.delivery_fixture import intent
from tests.infrastructure.polling_storage_fixture import PollingStorageFixture


class OperationsReaderTests(PollingStorageFixture):
    async def seed_queue(self) -> None:
        pending, routed, dead = await self.ingest("pending", "routed", "dead")
        await self.storage.inbox.complete_routing(routed.id, tuple(
            intent(status) for status in ("pending", "sending", "retry", "succeeded", "dead")
        ))
        self.sql(f"""UPDATE incoming_events SET id = 'routing', received_at_ms = 300,
            route_next_attempt_at_ms = 9000000000000 WHERE id = '{pending.id}';
            UPDATE incoming_events SET status = 'dead' WHERE id = '{dead.id}';
            UPDATE deliveries SET id = target_id, status = target_id,
                created_at_ms = CASE target_id WHEN 'retry' THEN 100 ELSE 200 END,
                next_attempt_at_ms = 9000000000000;
            INSERT INTO dead_letters VALUES ('route-letter', 'routing', '{dead.id}',
                'processor_failed', 'private-summary', 1, NULL, 0, 'open');
            INSERT INTO dead_letters VALUES ('delivery-letter', 'delivery', 'dead',
                'send_unknown', 'private-summary', 1, NULL, 0, 'open');""")

    async def test_counts_all_states_when_retries_are_in_the_future(self) -> None:
        """Given all states and future work; When sampled; Then count it and use creation age."""
        await self.seed_queue()
        async with open_operations_reader(self.settings) as reader:
            sample = await reader.sample(self.now)
        values = asdict(sample)
        self.assertEqual(tuple(values[name] for name in (
            "pending_events", "routed_events", "dead_events", "pending_deliveries",
            "sending_deliveries", "retry_deliveries", "succeeded_deliveries", "dead_deliveries",
            "open_routing_dlq", "open_delivery_dlq", "oldest_pending_at_ms",
        )), (1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 100))
        self.assertEqual(sample.as_of_ms, self.now)

    async def test_returns_empty_counts_when_database_has_no_work(self) -> None:
        """Given only a snapshot; When sampled; Then counts are zero and oldest is absent."""
        async with open_operations_reader(self.settings) as reader:
            sample = await reader.sample(self.now)
        self.assertIsNone(sample.oldest_pending_at_ms)
        self.assertEqual(sample.pending_events + sample.pending_deliveries, 0)

    async def test_uses_received_time_when_only_routing_is_pending(self) -> None:
        """Given future routing; When sampled; Then its receipt time determines oldest work."""
        await self.ingest("pending")
        self.sql("""UPDATE incoming_events SET received_at_ms=17,
            route_next_attempt_at_ms=9999999999999""")
        async with open_operations_reader(self.settings) as reader:
            sample = await reader.sample(self.now)
        self.assertEqual(sample.oldest_pending_at_ms, 17)

    async def test_reports_filesystem_provenance_when_database_clock_is_synthetic(self) -> None:
        """Given a live WAL and fake database time; When sampled; Then timestamp disk separately."""
        before = time_ns() // 1_000_000
        async with open_operations_reader(self.settings) as reader:
            sample = await reader.sample(7)
        after = time_ns() // 1_000_000
        footprint = sample.footprint
        self.assertLessEqual(before, footprint.sampled_at_ms)
        self.assertLessEqual(footprint.sampled_at_ms, after)
        self.assertEqual(footprint.provenance, "filesystem")
        self.assertEqual(footprint.database_bytes, self.path.stat().st_size)
        wal_stat = await asyncio.to_thread(Path(f"{self.path}-wal").stat)
        self.assertEqual(footprint.wal_bytes, wal_stat.st_size)
        self.assertGreater(footprint.free_bytes, 0)

    async def test_orders_globally_when_routing_and_deliveries_have_ties(self) -> None:
        """Given mixed future work; When listed; Then globally order ties and expose safe data."""
        await self.seed_queue()
        async with open_operations_reader(self.settings) as reader:
            items = await reader.list_queue()
        self.assertEqual([(item.kind, item.id) for item in items], [
            ("delivery", "pending"), ("delivery", "retry"), ("delivery", "sending"),
            ("routing", "routing"),
        ])
        self.assertNotIn("private", repr(items))
        self.assertEqual(set(asdict(items[0])), {
            "kind", "id", "event_id", "status", "next_attempt_at_ms", "attempts",
        })

    async def test_filters_before_global_limit_when_status_is_selected(self) -> None:
        """Given mixed work; When filtered; Then pending alone includes routing."""
        await self.seed_queue()
        cases: tuple[tuple[Literal["pending", "sending", "retry"], tuple[str, ...]], ...] = (
            ("pending", ("pending", "routing")), ("sending", ("sending",)), ("retry", ("retry",)),
        )
        async with open_operations_reader(self.settings) as reader:
            for status, expected in cases:
                with self.subTest(status=status):
                    items = await reader.list_queue(status=status)
                    self.assertEqual(tuple(item.id for item in items), expected)
            limited = await reader.list_queue(limit=2)
        self.assertEqual(tuple(item.id for item in limited), ("pending", "retry"))

    async def test_rejects_boolean_limits_when_integer_bounds_are_required(self) -> None:
        """Given invalid bounds including bool; When listing; Then reject before SQL."""
        async with open_operations_reader(self.settings) as reader:
            for limit in (True, False, 0, -1, 1001):
                with self.subTest(limit=limit), self.assertRaises(ValueConstraintError):
                    await reader.list_queue(limit=limit)

    async def test_rejects_invalid_status_when_caller_bypasses_types(self) -> None:
        """Given unsupported filter; When listing; Then report a safe value constraint."""
        script = """import asyncio, sys
from pathlib import Path
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_operations import open_operations_reader
async def main():
    async with open_operations_reader(SqliteSettings(Path(sys.argv[1]))) as reader:
        for kwargs in ({'status': 'private-invalid'}, {'limit': 1.5}, {'limit': '1'}):
            try:
                await reader.list_queue(**kwargs)
            except ValueConstraintError:
                continue
            raise AssertionError('invalid argument accepted')
asyncio.run(main())
"""
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, str(self.path), env=dict(os.environ, PYTHONPATH="src"),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        self.assertEqual((process.returncode, stdout, stderr), (0, b"", b""))

    async def test_rejects_invalid_clock_when_sample_time_is_not_nonnegative_integer(self) -> None:
        """Given invalid caller time; When sampling; Then reject without misclassifying storage."""
        async with open_operations_reader(self.settings) as reader:
            for value in (True, -1):
                with self.subTest(value=value), self.assertRaises(ValueConstraintError):
                    await reader.sample(value)

    async def test_rejects_corrupt_queue_when_persisted_attempts_are_negative(self) -> None:
        """Given invalid stored attempts; When reading; Then expose only fixed corruption."""
        await self.seed_queue()
        self.sql("UPDATE deliveries SET attempts = -1")
        async with open_operations_reader(self.settings) as reader:
            with self.assertRaises(StorageError) as raised:
                await reader.list_queue()
        self.assertEqual(raised.exception.category, "corrupt")

    async def test_rejects_corrupt_oldest_when_stored_receipt_is_not_integer(self) -> None:
        """Given private text in a timestamp; When sampled; Then sanitize the database error."""
        await self.ingest("pending")
        self.sql("UPDATE incoming_events SET received_at_ms = 'private-corrupt'")
        async with open_operations_reader(self.settings) as reader:
            with self.assertRaises(StorageError) as raised:
                await reader.sample(self.now)
        self.assertEqual(raised.exception.category, "corrupt")
        self.assertNotIn("private", str(raised.exception))

    async def test_wraps_counts_in_read_transaction_when_sample_is_requested(self) -> None:
        """Given pending work; When sampling; Then database reads share one read transaction."""
        await self.ingest("pending")
        async with open_operations_reader(self.settings) as reader:
            assert isinstance(reader, _SqliteOperationsReader)
            connection = reader._session._connection
            traces: list[str] = []
            await connection.set_trace_callback(traces.append)
            sample = await reader.sample(self.now)
        self.assertEqual(sample.pending_events, 1)
        self.assertEqual(traces[0], "BEGIN")
        self.assertEqual(traces[-1], "ROLLBACK")

    async def test_normalizes_disk_error_when_filesystem_observation_fails(self) -> None:
        """Given inaccessible filesystem metadata; When sampled; Then report only safe I/O."""
        async with open_operations_reader(self.settings) as reader:
            with (
                patch("relay_engine.infrastructure.sqlite_operations.disk_usage",
                      side_effect=OSError("private-path")),
                self.assertRaises(StorageError) as raised,
            ):
                await reader.sample(self.now)
        self.assertEqual(raised.exception.category, "io")

    async def test_bounds_queue_when_pending_work_exceeds_maximum_scan(self) -> None:
        """Given over 1000 pending events; When listed; Then default/max limits bound the result."""
        await self.ingest("pending")
        self.sql("""WITH RECURSIVE numbers(n) AS (VALUES(1) UNION ALL
                SELECT n+1 FROM numbers WHERE n<1001)
            INSERT INTO incoming_events (id, source_id, dedup_key, received_at_ms,
                payload_json, route_config_hash, route_next_attempt_at_ms)
            SELECT printf('queued-%04d', n), 'feed', printf('queued-%04d', n),
                1, '{}', route_config_hash, 1 FROM numbers CROSS JOIN incoming_events;""")
        async with open_operations_reader(self.settings) as reader:
            default = await reader.list_queue()
            maximum = await reader.list_queue(limit=1000)
        self.assertEqual((len(default), len(maximum)), (50, 1000))
        self.assertEqual(default, maximum[:50])

    async def test_measures_real_wal_when_database_path_is_a_symlink(self) -> None:
        """Given a symlink to live WAL storage; When sampled; Then measure its actual WAL."""
        alias = self.path.parent / "alias.db"
        alias.symlink_to(self.path)
        expected = await asyncio.to_thread(Path(f"{self.path}-wal").stat)
        async with open_operations_reader(SqliteSettings(alias)) as reader:
            sample = await reader.sample(self.now)
        self.assertEqual(sample.footprint.wal_bytes, expected.st_size)
