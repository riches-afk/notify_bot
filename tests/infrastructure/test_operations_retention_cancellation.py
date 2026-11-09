import asyncio
import sqlite3
import threading
from contextlib import closing
from unittest.mock import patch

from relay_engine.domain.inbox import StorageError
from tests.application.blocking_fixture import turn
from tests.infrastructure.operations_retention_fixture import OperationsRetentionFixture


class OperationsRetentionCancellationTests(OperationsRetentionFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.loop = asyncio.get_running_loop()

        def pause() -> int:
            self.loop.call_soon_threadsafe(self.entered.set)
            if not self.release.wait(5):
                raise TimeoutError("retention gate timed out")
            return 0

        await self.connection.create_function("test_retention_pause", 0, pause)

    async def test_drains_rollback_when_retention_is_cancelled_repeatedly(self) -> None:
        """Given blocked parent DELETE; When cancelled twice; Then rollback before unlocking."""
        before = self.family_rows()
        self.sql("""CREATE TRIGGER pause_retention BEFORE DELETE ON incoming_events
            BEGIN SELECT test_retention_pause(); END;""")
        task = asyncio.create_task(self.maintenance.retain(1000))
        rollback_queued = asyncio.Event()
        rollback = self.connection.rollback

        async def observe_rollback() -> None:
            rollback_queued.set()
            await rollback()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", observe_rollback):
                task.cancel()
                await asyncio.wait_for(rollback_queued.wait(), 5)
                task.cancel()
                await turn()
                self.assertTrue(self.session._lock.locked())
                self.assertFalse(task.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
        finally:
            self.release.set()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.family_rows(), before)
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(await self.maintenance.retain(1000), 1)

    async def test_keeps_family_delete_when_cancellation_follows_queued_commit(self) -> None:
        """Given a queued COMMIT; When cancelled; Then durable state may already be pruned."""
        def trace(sql: str) -> None:
            if sql == "COMMIT":
                self.loop.call_soon_threadsafe(self.entered.set)
                if not self.release.wait(5):
                    raise TimeoutError("retention COMMIT timed out")

        await self.connection.set_trace_callback(trace)
        rollback_queued = asyncio.Event()
        rollback = self.connection.rollback

        async def observe_rollback() -> None:
            rollback_queued.set()
            await rollback()

        task = asyncio.create_task(self.maintenance.retain(1000))
        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", observe_rollback):
                task.cancel()
                await asyncio.wait_for(rollback_queued.wait(), 5)
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
        finally:
            self.release.set()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.rows("SELECT * FROM deliveries"), ())
        self.assertEqual(await self.maintenance.retain(1000), 0)

    async def test_drains_close_when_context_exit_is_cancelled_repeatedly(self) -> None:
        """Given blocked physical close; When cancelled twice; Then keep ownership until drained."""
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        close = self.connection.close

        async def blocked_close() -> None:
            entered.set()
            await release.wait()
            await close()
            finished.set()

        try:
            with patch.object(self.connection, "close", blocked_close):
                task = asyncio.create_task(self.stack.aclose())
                await asyncio.wait_for(entered.wait(), 5)
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
        finally:
            release.set()
        self.assertTrue(finished.is_set())
        with self.assertRaises(StorageError) as raised:
            await self.maintenance.retain(1000)
        self.assertEqual(raised.exception.category, "closed")

    async def test_rechecks_family_when_another_writer_finishes_before_admission(self) -> None:
        """Given an uncommitted active sibling; When retention waits for its writer; Then keep it.
        """
        admission = asyncio.Event()

        def trace(sql: str) -> None:
            if sql == "BEGIN IMMEDIATE":
                self.loop.call_soon_threadsafe(admission.set)

        await self.connection.set_trace_callback(trace)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE deliveries SET status='retry' WHERE id='sibling'")
            task = asyncio.create_task(self.maintenance.retain(1000))
            try:
                await asyncio.wait_for(admission.wait(), 5)
            finally:
                writer.commit()
            removed = await asyncio.wait_for(task, 5)
        self.assertEqual(removed, 0)
        self.assertEqual(len(self.rows("SELECT * FROM delivery_attempts")), 6)
