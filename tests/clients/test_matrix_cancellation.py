import asyncio

from tests.clients.matrix_fixture import MatrixFixture, request, turn


class MatrixCancellationTests(MatrixFixture):
    async def test_drains_send_when_caller_is_repeatedly_cancelled(self) -> None:
        """Given an active send; When repeatedly cancelled; Then drain and preserve first cancel."""
        self.session.release.clear()
        sending = asyncio.create_task(self.client.send(request()))
        try:
            await asyncio.wait_for(self.session.entered.wait(), 5)
            sending.cancel("first cancellation")
            await asyncio.wait_for(self.session.cancel_requested.wait(), 5)
            sending.cancel("later cancellation")
            await turn()
            self.assertFalse(sending.done())
            self.assertEqual(self.session.active, 1)
            self.session.release.set()
            with self.assertRaises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(sending, 5)
            self.assertEqual(raised.exception.args, ("first cancellation",))
            self.assertEqual(len(self.session.cancellations), 1)
        finally:
            self.session.release.set()
            await asyncio.gather(sending, return_exceptions=True)

    async def test_retains_lock_when_cancelled_send_is_physically_draining(self) -> None:
        """Given a cancelled physical tail; When another sends; Then hold capacity until drain."""
        self.session.release.clear()
        first = asyncio.create_task(self.client.send(request()))
        await asyncio.wait_for(self.session.entered.wait(), 5)
        first.cancel()
        await asyncio.wait_for(self.session.cancel_requested.wait(), 5)
        second = asyncio.create_task(self.client.send(request(delivery_id="second")))
        try:
            await turn()
            self.assertEqual(len(self.session.messages), 1)
            self.assertFalse(second.done())
            self.session.release.set()
            await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 5)
        finally:
            self.session.release.set()
            await asyncio.gather(first, second, return_exceptions=True)
        self.assertEqual(self.session.peak, 1)
        self.assertEqual(len(self.session.messages), 2)

    async def test_preserves_cancel_when_physical_send_has_late_fault(self) -> None:
        """Given a late fault; When already cancelled; Then first cancellation owns exit."""
        self.session.release.clear()
        self.session.failure = RuntimeError("late synthetic defect")
        sending = asyncio.create_task(self.client.send(request()))
        try:
            await asyncio.wait_for(self.session.entered.wait(), 5)
            sending.cancel("owned cancellation")
            await asyncio.wait_for(self.session.cancel_requested.wait(), 5)
            self.session.release.set()
            with self.assertRaises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(sending, 5)
            self.assertEqual(raised.exception.args, ("owned cancellation",))
            self.assertEqual(self.session.active, 0)
        finally:
            self.session.release.set()
            await asyncio.gather(sending, return_exceptions=True)

    async def test_preserves_identity_when_session_raises_cancellation(self) -> None:
        """Given a session-owned cancellation; When sending; Then propagate its exact identity."""
        cancellation = asyncio.CancelledError("session cancellation")
        self.session.failure = cancellation

        with self.assertRaises(asyncio.CancelledError) as raised:
            await self.client.send(request())

        self.assertIs(raised.exception, cancellation)

    async def test_leaves_active_send_when_queued_caller_is_cancelled(self) -> None:
        """Given active/queued sends; When queued caller cancels; Then leave active untouched."""
        self.session.release.clear()
        active = asyncio.create_task(self.client.send(request()))
        await asyncio.wait_for(self.session.entered.wait(), 5)
        queued = asyncio.create_task(self.client.send(request(delivery_id="queued")))
        try:
            await turn()
            queued.cancel("queued cancellation")
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(queued, 5)
            self.assertEqual(self.session.cancellations, [])
            self.assertEqual(len(self.session.messages), 1)
        finally:
            self.session.release.set()
            await asyncio.gather(active, queued, return_exceptions=True)

    async def test_drains_close_when_caller_is_repeatedly_cancelled(self) -> None:
        """Given a held close; When repeatedly cancelled; Then physically close only once."""
        await self.client.send(request())
        self.session.close_release.clear()
        closing = asyncio.create_task(self.client.aclose())
        try:
            await asyncio.wait_for(self.session.close_entered.wait(), 5)
            closing.cancel("first close cancellation")
            await turn()
            closing.cancel("later close cancellation")
            await turn()
            self.assertFalse(closing.done())
            self.session.close_release.set()
            with self.assertRaises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(closing, 5)
            self.assertEqual(raised.exception.args, ("first close cancellation",))
        finally:
            self.session.close_release.set()
            await asyncio.gather(closing, return_exceptions=True)
        self.assertEqual(self.session.events[-1], "close_drained")
        self.assertEqual(self.session.closes, 1)

    async def test_drains_send_before_close_when_close_is_cancelled_repeatedly(self) -> None:
        """Given a physical send; When close is cancelled; Then never close beneath active work."""
        self.session.release.clear()
        sending = asyncio.create_task(self.client.send(request()))
        await asyncio.wait_for(self.session.entered.wait(), 5)
        closing = asyncio.create_task(self.client.aclose())
        try:
            await turn()
            closing.cancel("first close cancellation")
            await turn()
            closing.cancel("later close cancellation")
            await turn()
            self.assertFalse(closing.done())
            self.assertEqual(self.session.closes, 0)
            self.session.release.set()
            await asyncio.wait_for(sending, 5)
            with self.assertRaises(asyncio.CancelledError) as raised:
                await asyncio.wait_for(closing, 5)
            self.assertEqual(raised.exception.args, ("first close cancellation",))
        finally:
            self.session.release.set()
            await asyncio.gather(sending, closing, return_exceptions=True)
        self.assertEqual(self.session.events,
                         ["send_entered", "send_drained", "close_entered", "close_drained"])

    async def test_preserves_timeout_when_physical_send_succeeds_after_deadline(self) -> None:
        """Given an external logical deadline; When it expires; Then time out only after drain."""
        self.session.release.clear()
        deadline = asyncio.timeout(None)

        async def attempt() -> None:
            async with deadline:
                await self.client.send(request())

        sending = asyncio.create_task(attempt())
        try:
            await asyncio.wait_for(self.session.entered.wait(), 5)
            deadline.reschedule(asyncio.get_running_loop().time())
            await asyncio.wait_for(self.session.cancel_requested.wait(), 5)
            self.assertFalse(sending.done())
            self.session.release.set()
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(sending, 5)
        finally:
            self.session.release.set()
            await asyncio.gather(sending, return_exceptions=True)
