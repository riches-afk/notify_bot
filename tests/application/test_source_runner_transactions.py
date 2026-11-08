import asyncio
import threading
from unittest.mock import patch

from relay_engine.infrastructure.sqlite_inbox import _SqliteInbox
from tests.application.source_runner_fixture import SourceRunnerFixture, turn


class SourceRunnerTransactionTests(SourceRunnerFixture):
    async def gate_sql(self, prefix: str) -> None:
        assert isinstance(self.inbox, _SqliteInbox)
        self.connection = self.inbox._session._connection
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        loop = asyncio.get_running_loop()

        def trace(statement: str) -> None:
            if statement.startswith(prefix):
                loop.call_soon_threadsafe(self.entered.set)
                if not self.release.wait(10):
                    raise TimeoutError("test SQLite barrier timed out")

        await self.connection.set_trace_callback(trace)

    async def test_skips_overlap_when_real_sqlite_commit_is_blocked(self) -> None:
        """Given queued COMMIT; When ticks overlap; Then no second checkpoint or fetch starts."""
        await self.gate_sql("COMMIT")
        runner = self.runner()
        running = asyncio.create_task(runner.run_once())
        try:
            await asyncio.wait_for(self.entered.wait(), 5)

            await asyncio.wait_for(runner.run_once(), 5)

            self.assertEqual(self.repository.calls, ["backlog", "checkpoint", "commit"])
            self.assertEqual(len(self.source.checkpoints), 1)
            self.assertEqual(self.notifications, [])
        finally:
            self.release.set()
            await asyncio.wait_for(running, 5)
        self.assertEqual(self.notifications, ["committed"])

    async def test_keeps_gate_through_rollback_when_insert_is_cancelled_repeatedly(self) -> None:
        """Given a blocked insert; When cancelled repeatedly; Then rollback drains before reuse."""
        await self.seed_checkpoint("before")
        await self.gate_sql("INSERT INTO incoming_events")
        runner = self.runner()
        running = asyncio.create_task(runner.run_once())
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", rollback):
                running.cancel()
                await asyncio.wait_for(queued.wait(), 5)

                for _ in range(3):
                    running.cancel()
                    await turn()
                    await asyncio.wait_for(runner.run_once(), 5)
                    self.assertFalse(running.done())
                    self.assertEqual(len(self.source.checkpoints), 1)
                    self.assertEqual(self.repository.calls, ["backlog", "checkpoint", "commit"])
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
        finally:
            self.release.set()
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(await self.inbox.list_due_events(self.now, 10), ())
        self.assertEqual(self.notifications, [])
        self.assertEqual(self.reports.items, [])
        await runner.run_once()
        self.assertEqual(self.source.checkpoints, ["before", "before"])

    async def test_recovers_persisted_cursor_when_cancellation_follows_queued_commit(self) -> None:
        """Given queued COMMIT; When cancellation obscures success; Then next fetch reads SQLite."""
        await self.seed_checkpoint("before")
        await self.gate_sql("COMMIT")
        runner = self.runner()
        running = asyncio.create_task(runner.run_once())
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", rollback):
                running.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                running.cancel()
                await turn()
                await asyncio.wait_for(runner.run_once(), 5)
                self.assertFalse(running.done())
                self.assertEqual(len(self.source.checkpoints), 1)
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
        finally:
            self.release.set()
        self.assertEqual(self.notifications, [])
        self.assertEqual(self.reports.items, [])

        await runner.run_once()

        self.assertEqual(self.source.checkpoints, ["before", {"page": 1}])
        self.assertEqual(len(await self.inbox.list_due_events(self.now, 10)), 1)
        self.assertEqual(self.repository.results, [0])
