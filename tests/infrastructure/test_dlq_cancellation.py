import asyncio
from unittest.mock import patch

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin
from tests.infrastructure.dlq_gate import DlqGateFixture


class DlqCancellationTests(DlqGateFixture):
    async def test_drains_rollback_when_requeue_is_cancelled_repeatedly(self) -> None:
        """Given paused audit SQL; When cancelled twice; Then drain rollback before unlock."""
        before = (self.rows("SELECT * FROM deliveries"), self.rows("SELECT * FROM dead_letters"))
        self.sql("""CREATE TRIGGER pause_audit BEFORE UPDATE ON dead_letters
            BEGIN SELECT test_pause(); END;""")
        writer = asyncio.create_task(self.admin.requeue(self.delivery_request))
        queued = asyncio.Event()
        rollback = self.connection.rollback

        async def observe_rollback() -> None:
            queued.set()
            await rollback()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", observe_rollback):
                writer.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                writer.cancel()
                barrier = asyncio.Event()
                self.loop.call_soon(barrier.set)
                await barrier.wait()
                self.assertTrue(self.session._lock.locked())
                self.assertFalse(writer.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
        finally:
            self.release.set()

        self.assertEqual((self.rows("SELECT * FROM deliveries"),
                          self.rows("SELECT * FROM dead_letters")), before)
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(await self.admin.requeue(self.delivery_request), "requeued")

    async def test_keeps_durable_requeue_when_queued_commit_is_cancelled(self) -> None:
        """Given queued requeue COMMIT; When cancelled; Then reopen and trust persisted audit."""
        await self.gate_commit()
        writer = asyncio.create_task(self.admin.requeue(self.routing_request))
        queued = asyncio.Event()
        rollback = self.connection.rollback

        async def observe_rollback() -> None:
            queued.set()
            await rollback()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", observe_rollback):
                writer.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
        finally:
            self.release.set()
        await self.admins.aclose()

        async with open_dlq_admin(self.settings) as reopened:
            result = await reopened.requeue(self.routing_request)

        self.assertEqual(result, "already_requeued")
        self.assertEqual(self.rows("""SELECT state, requeue_count FROM dead_letters
            WHERE id = 'routing-letter'"""), (("requeued", 1),))
        self.assertEqual(self.rows("""SELECT status FROM incoming_events
            WHERE id IN (SELECT origin_id FROM dead_letters WHERE origin_kind = 'routing')"""),
                         (("pending",),))

    async def test_serializes_context_read_when_requeue_holds_session_lock(self) -> None:
        """Given uncommitted requeue; When context is read; Then wait and observe pending state."""
        self.sql("""CREATE TRIGGER pause_audit BEFORE UPDATE ON dead_letters
            BEGIN SELECT test_pause(); END;""")
        writer = asyncio.create_task(self.admin.requeue(self.delivery_request))
        started = asyncio.Event()

        async def read() -> str:
            started.set()
            context = await self.admin.read_requeue_context("delivery-letter")
            assert context is not None
            return context.origin_status

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            reader = asyncio.create_task(read())
            await started.wait()
            self.assertFalse(reader.done())
        finally:
            self.release.set()
        results = await asyncio.wait_for(asyncio.gather(writer, reader), 5)

        self.assertEqual(results, ["requeued", "pending"])

    async def test_drains_connection_close_when_cleanup_is_cancelled_repeatedly(self) -> None:
        """Given paused cleanup; When cancelled twice; Then finish closing before exit."""
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        close = self.connection.close

        async def paused_close() -> None:
            entered.set()
            await release.wait()
            await close()
            finished.set()

        try:
            with patch.object(self.connection, "close", paused_close):
                cleanup = asyncio.create_task(self.admins.aclose())
                await asyncio.wait_for(entered.wait(), 5)
                cleanup.cancel()
                barrier = asyncio.Event()
                self.loop.call_soon(barrier.set)
                await barrier.wait()
                cleanup.cancel()
                barrier.clear()
                self.loop.call_soon(barrier.set)
                await barrier.wait()
                self.assertFalse(cleanup.done())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(cleanup, 5)
        finally:
            release.set()

        self.assertTrue(finished.is_set())
        with self.assertRaises(StorageError) as raised:
            await self.admin.read_requeue_context("delivery-letter")
        self.assertEqual(raised.exception.category, "closed")

    async def test_rolls_back_routing_when_clock_raises_before_write(self) -> None:
        """Given a failing clock; When routing requeues; Then preserve the audit and origin."""
        def fail_clock() -> int:
            raise ValueConstraintError("test clock failed")

        before = self.rows("SELECT * FROM incoming_events")
        async with open_dlq_admin(self.settings, clock=fail_clock) as admin:

            with self.assertRaises(ValueConstraintError):
                await admin.requeue(self.routing_request)

        self.assertEqual(self.rows("SELECT * FROM incoming_events"), before)
