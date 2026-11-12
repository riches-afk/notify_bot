import asyncio

from relay_engine.domain.matrix import MatrixMessage, MatrixReceipt
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.models import SendResult
from tests.clients.matrix_fixture import MatrixFixture, RecordingMatrixSession, request, turn


class FalsyFault(RuntimeError):
    def __bool__(self) -> bool:
        return False


class CancelAfterSendSession(RecordingMatrixSession):
    owner: asyncio.Task[SendResult]

    async def send_encrypted(self, message: MatrixMessage) -> MatrixReceipt:
        try:
            return await super().send_encrypted(message)
        finally:
            asyncio.get_running_loop().call_soon(self.owner.cancel, "later cancellation")


class MatrixFailureOrderTests(MatrixFixture):
    async def test_preserves_falsy_fatal_when_caller_cancels_after_child_failure(self) -> None:
        """Given a completed falsy fault; When caller cancels; Then preserve exact identity."""
        await self.assert_completed_fatal_precedes_cancel(FalsyFault("synthetic falsy defect"))

    async def test_preserves_fatal_when_caller_cancels_after_child_failure(self) -> None:
        """Given a completed fault; When caller cancels; Then preserve exact fatal identity."""
        await self.assert_completed_fatal_precedes_cancel(RuntimeError("synthetic defect"))

    async def assert_completed_fatal_precedes_cancel(self, fault: RuntimeError) -> None:
        tasks_before = asyncio.all_tasks()
        session = CancelAfterSendSession()
        session.failure = fault
        self.sessions.session = session
        self.session = session
        session.owner = asyncio.create_task(self.client.send(request()))
        try:
            with self.assertRaises(RuntimeError) as raised:
                await asyncio.wait_for(session.owner, 5)
            self.assertIs(raised.exception, fault)
        finally:
            await asyncio.gather(session.owner, return_exceptions=True)
            await self.client.aclose()
        self.assertEqual(session.active, 0)
        self.assertEqual(session.events,
                         ["send_entered", "send_drained", "close_entered", "close_drained"])
        self.assertEqual(session.closes, 1)
        self.assertEqual(asyncio.all_tasks(), tasks_before)

    async def test_preserves_cancel_when_completed_child_has_expected_failure(self) -> None:
        """Given a completed known send failure; When caller cancels; Then cancellation wins."""
        session = CancelAfterSendSession()
        session.failure = MatrixSessionError("unknown")
        self.sessions.session = session
        self.session = session

        session.owner = asyncio.create_task(self.client.send(request()))

        try:
            with self.assertRaises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(session.owner, 5)
            self.assertEqual(raised.exception.args, ("later cancellation",))
        finally:
            await asyncio.gather(session.owner, return_exceptions=True)

    async def test_preserves_cancel_when_completed_child_succeeded(self) -> None:
        """Given a completed successful send; When caller cancels; Then do not return success."""
        session = CancelAfterSendSession()
        self.sessions.session = session
        self.session = session

        session.owner = asyncio.create_task(self.client.send(request()))

        try:
            with self.assertRaises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(session.owner, 5)
            self.assertEqual(raised.exception.args, ("later cancellation",))
        finally:
            await asyncio.gather(session.owner, return_exceptions=True)

    async def test_drains_late_falsy_fault_when_caller_cancels_repeatedly(self) -> None:
        """Given a late falsy fault; When cancelled twice; Then drain and keep first cancel."""
        tasks_before = asyncio.all_tasks()
        self.session.release.clear()
        self.session.failure = FalsyFault("late synthetic defect")
        sending = asyncio.create_task(self.client.send(request()))
        closing: asyncio.Task[None] | None = None
        try:
            await asyncio.wait_for(self.session.entered.wait(), 5)
            sending.cancel("first cancellation")
            await asyncio.wait_for(self.session.cancel_requested.wait(), 5)
            closing = asyncio.create_task(self.client.aclose())
            sending.cancel("later cancellation")
            await turn()
            self.assertFalse(sending.done())
            self.assertFalse(closing.done())
            self.assertEqual(self.session.active, 1)
            self.assertEqual(self.session.closes, 0)
            self.session.release.set()
            with self.assertRaises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(sending, 5)
            self.assertEqual(raised.exception.args, ("first cancellation",))
            await asyncio.wait_for(closing, 5)
        finally:
            self.session.release.set()
            await asyncio.gather(sending, return_exceptions=True)
            if closing is not None:
                await asyncio.gather(closing, return_exceptions=True)
        self.assertEqual(len(self.session.cancellations), 1)
        self.assertEqual(self.session.active, 0)
        self.assertEqual(self.session.events,
                         ["send_entered", "send_drained", "close_entered", "close_drained"])
        self.assertEqual(self.session.closes, 1)
        self.assertEqual(asyncio.all_tasks(), tasks_before)
