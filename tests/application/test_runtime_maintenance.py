import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import patch

from relay_engine.contracts.operations import MaintenanceRepository
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.runtime_clock_fixture import ManualClock
from tests.application.runtime_fixture import RuntimeFixture
from tests.application.test_runtime_failures import FalsyFailure


class RetentionPort:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.error: RuntimeError | None = None

    async def retain(self, cutoff_ms: int, *, limit: int = 100) -> int:
        self.calls.append((cutoff_ms, limit))
        self.entered.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return 100


class RuntimeMaintenanceTests(RuntimeFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clock = ManualClock()
        self.runtime._settings = self.clock.settings()
        self.retention = RetentionPort()
        self.cleanup_error: LookupError | None = None

        @asynccontextmanager
        async def repository(settings: SqliteSettings) -> AsyncIterator[MaintenanceRepository]:
            try:
                yield self.retention
            finally:
                if self.cleanup_error is not None:
                    raise self.cleanup_error

        self.enterContext(patch(
            "relay_engine.application.runtime_maintenance.open_maintenance_repository", repository,
        ))

    async def test_limits_one_hourly_pass_when_all_chunks_are_full(self) -> None:
        """Given full retention chunks; When one hour elapses; Then execute at most ten chunks."""
        running = await self.start_runtime()
        try:
            first = await asyncio.wait_for(self.clock.retentions.get(), 5)
            self.assertEqual(self.retention.calls, [])

            self.clock.advance(first)
            await asyncio.wait_for(self.clock.retentions.get(), 5)

            cutoff = self.clock.now - 30 * 86_400_000
            self.assertEqual(self.retention.calls, [(cutoff, 100)] * 10)
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)

    async def test_drains_current_chunk_when_stop_prevents_the_next_chunk(self) -> None:
        """Given admitted retention; When stopped; Then drain the transaction without more work."""
        self.retention.release.clear()
        running = await self.start_runtime()
        first = await asyncio.wait_for(self.clock.retentions.get(), 5)
        self.clock.advance(first)
        await asyncio.wait_for(self.retention.entered.wait(), 5)

        self.runtime.stop()
        try:
            self.assertFalse(running.done())
            self.assertEqual(len(self.retention.calls), 1)
        finally:
            self.retention.release.set()
            await asyncio.wait_for(running, 5)
        self.assertEqual(len(self.retention.calls), 1)

    async def test_preserves_retention_failure_when_cleanup_also_fails(self) -> None:
        """Given retention and cleanup failures; When a chunk fails; Then keep the first object."""
        failure = FalsyFailure("retain")
        self.retention.error = failure
        self.cleanup_error = LookupError("later cleanup")
        running = await self.start_runtime()
        interval = await asyncio.wait_for(self.clock.retentions.get(), 5)

        self.clock.advance(interval)
        with self.assertRaises(FalsyFailure) as raised:
            await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.sources.sources[0].closed)

    async def test_clamps_cutoff_when_retention_predates_the_epoch(self) -> None:
        """Given early UTC clock; When retention runs; Then pass valid zero cutoff to storage."""
        self.clock.now = 0
        running = await self.start_runtime()
        try:
            interval = await asyncio.wait_for(self.clock.retentions.get(), 5)
            self.clock.advance(interval)
            await asyncio.wait_for(self.clock.retentions.get(), 5)

            self.assertEqual(self.retention.calls, [(0, 100)] * 10)
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)
