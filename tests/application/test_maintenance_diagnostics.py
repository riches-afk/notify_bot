import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import Mock, patch

from relay_engine.application.diagnostics import BufferedDiagnostics, NullDiagnostics
from relay_engine.application.runtime_maintenance import maintain
from relay_engine.application.runtime_tasks import RuntimeTasks
from relay_engine.contracts.operations import MaintenanceRepository
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.runtime_clock_fixture import ManualClock
from tests.infrastructure.operations_retention_fixture import OperationsRetentionFixture


class MaintenanceDiagnosticsTests(OperationsRetentionFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clock = ManualClock()
        self.stopped = asyncio.Event()
        self.tasks = RuntimeTasks(self.stopped.set)
        self.diagnostics = BufferedDiagnostics("run", clock=lambda: self.clock.now)

        @asynccontextmanager
        async def repository(settings: SqliteSettings) -> AsyncIterator[MaintenanceRepository]:
            yield self.maintenance

        self.enterContext(patch(
            "relay_engine.application.runtime_maintenance.open_maintenance_repository", repository,
        ))

    async def test_records_removed_counts_when_sqlite_batches_return_normally(self) -> None:
        """Given 106 eligible families; When one pass completes; Then ACK exact batch counts."""
        self.add_empty_families(105)
        original = self.maintenance.retain

        async def retain(cutoff_ms: int, *, limit: int = 100) -> int:
            result = await original(cutoff_ms, limit=limit)
            self.clock.elapsed += 0.125
            return result

        with patch.object(self.maintenance, "retain", retain):
            running = asyncio.create_task(maintain(
                self.settings, self.stopped, retention_days=30, timing=self.clock.settings(),
                tasks=self.tasks, diagnostics=self.diagnostics,
            ))
            try:
                interval = await asyncio.wait_for(self.clock.retentions.get(), 5)
                self.clock.advance(interval)
                await asyncio.wait_for(self.clock.retentions.get(), 5)
            finally:
                self.stopped.set()
                await asyncio.wait_for(running, 5)

        details = [record.detail for record in self.diagnostics.drain_records()]
        self.assertEqual([(item.stage, item.outcome, item.measurements.item_count,
                           item.measurements.duration_ms) for item in details], [
            ("retention", "started", 100, None), ("retention", "succeeded", 100, 125),
            ("retention", "started", 100, None), ("retention", "succeeded", 6, 125),
        ])

    async def test_emits_no_ack_when_cancel_follows_durable_retention(self) -> None:
        """Given committed SQLite with a held return; When cancelled; Then emit request only."""
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.maintenance.retain

        async def retain(cutoff_ms: int, *, limit: int = 100) -> int:
            result = await original(cutoff_ms, limit=limit)
            entered.set()
            await release.wait()
            return result

        with patch.object(self.maintenance, "retain", retain):
            running = asyncio.create_task(maintain(
                self.settings, self.stopped, retention_days=30, timing=self.clock.settings(),
                tasks=self.tasks, diagnostics=self.diagnostics,
            ))
            try:
                interval = await asyncio.wait_for(self.clock.retentions.get(), 5)
                self.clock.advance(interval)
                await asyncio.wait_for(entered.wait(), 5)
                running.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await running
            finally:
                release.set()
                self.stopped.set()
                await asyncio.gather(running, return_exceptions=True)

        details = [record.detail for record in self.diagnostics.drain_records()]
        self.assertEqual([(item.stage, item.outcome) for item in details],
                         [("retention", "started")])
        self.assertEqual(self.rows("SELECT * FROM deliveries"), ())

    async def test_emits_no_ack_when_sqlite_retention_fails(self) -> None:
        """Given a real DELETE failure; When retaining; Then propagate without a success ACK."""
        self.sql("""CREATE TRIGGER abort_retention BEFORE DELETE ON incoming_events BEGIN
            SELECT RAISE(ABORT, 'private https://user:secret@host/'); END;""")
        running = asyncio.create_task(maintain(
            self.settings, self.stopped, retention_days=30, timing=self.clock.settings(),
            tasks=self.tasks, diagnostics=self.diagnostics,
        ))
        interval = await asyncio.wait_for(self.clock.retentions.get(), 5)
        self.clock.advance(interval)
        with self.assertRaises(StorageError):
            await asyncio.wait_for(running, 5)

        details = [record.detail for record in self.diagnostics.drain_records()]
        self.assertEqual([(item.stage, item.outcome) for item in details],
                         [("retention", "started")])
        self.assertNotIn("private", repr(details))

    async def test_reads_no_extra_metadata_or_clocks_when_debug_is_disabled(self) -> None:
        """Given disabled diagnostics; When retaining real data; Then read only the cutoff clock."""
        monotonic = Mock(side_effect=AssertionError("disabled diagnostic clock"))
        clock = Mock(return_value=self.clock.now)
        timing = replace(self.clock.settings(), monotonic=monotonic, clock=clock)
        with patch.object(NullDiagnostics, "emit", side_effect=AssertionError("disabled emit")):
            running = asyncio.create_task(maintain(
                self.settings, self.stopped, retention_days=30, timing=timing,
                tasks=self.tasks, diagnostics=NullDiagnostics(),
            ))
            try:
                interval = await asyncio.wait_for(self.clock.retentions.get(), 5)
                self.clock.advance(interval)
                await asyncio.wait_for(self.clock.retentions.get(), 5)
            finally:
                self.stopped.set()
                await asyncio.wait_for(running, 5)

        clock.assert_called_once_with()
        monotonic.assert_not_called()
