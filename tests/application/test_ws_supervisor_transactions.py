import asyncio
import threading
from dataclasses import replace
from unittest.mock import patch

from relay_engine.domain.streaming import StreamPolicy
from relay_engine.infrastructure.sqlite_inbox import _SqliteInbox
from tests.application.source_runner_fixture import turn
from tests.application.ws_supervisor_fixture import WsSupervisorFixture, batch


class WsSupervisorTransactionTests(WsSupervisorFixture):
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

    async def test_finishes_commit_when_stop_arrives_during_physical_sqlite_commit(self) -> None:
        """Given a blocked COMMIT; When stopped; Then finish ingestion before iterator close."""
        self.iterator.steps = [batch(checkpoint="after")]
        binding = replace(self.binding, policy=StreamPolicy("checkpoint"))
        await self.gate_sql("COMMIT")
        supervisor = self.supervisor(binding=binding)
        running = self.start(supervisor)
        try:
            await asyncio.wait_for(self.entered.wait(), 5)

            supervisor.stop()
            await turn()
            self.assertFalse(running.done())
            self.assertEqual(self.iterator.calls, 1)
            self.assertEqual(self.iterator.close_calls, 0)
            self.assertEqual(self.notifications, [])
        finally:
            self.release.set()
            await asyncio.wait_for(running, 5)

        self.assertEqual(await self.inbox.get_checkpoint("feed"), "after")
        self.assertEqual(self.notifications, ["committed"])
        self.assertTrue(self.iterator.closed)

    async def test_drains_commit_once_when_root_cancellation_is_repeated(self) -> None:
        """Given queued COMMIT; When cancellation repeats; Then own physical drain before close."""
        self.iterator.steps = [batch(checkpoint="after")]
        binding = replace(self.binding, policy=StreamPolicy("checkpoint"))
        await self.gate_sql("COMMIT")
        queued = asyncio.Event()
        original = self.connection.rollback
        rollbacks: list[str] = []

        async def rollback() -> None:
            rollbacks.append("rollback")
            queued.set()
            await original()

        supervisor = self.supervisor(binding=binding)
        before = asyncio.all_tasks()
        with patch.object(self.connection, "rollback", rollback):
            running = self.start(supervisor)
            try:
                await asyncio.wait_for(self.entered.wait(), 5)
                running.cancel()
                await asyncio.wait_for(queued.wait(), 5)

                for _ in range(3):
                    running.cancel()
                    await turn()
                    self.assertFalse(running.done())
                    self.assertEqual(self.iterator.close_calls, 0)
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
            finally:
                self.release.set()

        self.assertEqual(rollbacks, ["rollback"])
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "after")
        self.assertEqual(self.notifications, [])
        self.assertTrue(self.iterator.closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_rolls_back_batch_when_root_is_cancelled_during_insert(self) -> None:
        """Given a blocked insert; When root is cancelled; Then roll back events and checkpoint."""
        await self.seed_checkpoint("before")
        self.iterator.steps = [batch(checkpoint="after")]
        binding = replace(self.binding, policy=StreamPolicy("checkpoint"))
        await self.gate_sql("INSERT INTO incoming_events")
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        supervisor = self.supervisor(binding=binding)
        with patch.object(self.connection, "rollback", rollback):
            running = self.start(supervisor)
            try:
                await asyncio.wait_for(self.entered.wait(), 5)

                running.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                self.assertEqual(self.iterator.close_calls, 0)
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
            finally:
                self.release.set()

        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(await self.inbox.list_due_events(self.now, 10), ())
        self.assertTrue(self.iterator.closed)
