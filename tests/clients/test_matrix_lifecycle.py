import asyncio

from relay_engine.domain.errors import ValueConstraintError
from tests.clients.matrix_fixture import MatrixFixture, request, turn


class MatrixLifecycleTests(MatrixFixture):
    async def test_serializes_sends_when_callers_overlap(self) -> None:
        """Given a held physical send; When another sends; Then retain one-session serialization."""
        self.session.release.clear()
        first = asyncio.create_task(self.client.send(request(delivery_id="first")))
        await asyncio.wait_for(self.session.entered.wait(), 5)
        second = asyncio.create_task(self.client.send(request(delivery_id="second")))
        try:
            await turn()
            self.assertEqual(len(self.session.messages), 1)
            self.assertFalse(second.done())
        finally:
            self.session.release.set()
            await asyncio.wait_for(asyncio.gather(first, second), 5)
        self.assertEqual(self.session.peak, 1)
        self.assertEqual(len(self.session.messages), 2)
        self.assertEqual(len(self.sessions.calls), 1)

    async def test_stops_admission_when_close_waits_for_active_send(self) -> None:
        """Given active/queued sends; When closing; Then drain active and reject queued/new work."""
        self.session.release.clear()
        active = asyncio.create_task(self.client.send(request()))
        await asyncio.wait_for(self.session.entered.wait(), 5)
        queued = asyncio.create_task(self.client.send(request(delivery_id="queued")))
        await turn()
        closing = asyncio.create_task(self.client.aclose())
        try:
            await turn()
            self.assertFalse(closing.done())
            self.assertEqual(self.session.closes, 0)
            with self.assertRaises(ValueConstraintError):
                await self.client.send(request())
            with self.assertRaises(ValueConstraintError):
                await self.client.validate_destination({"url_env": "MATRIX_ROOM_ID"})
            self.session.release.set()
            await asyncio.wait_for(active, 5)
            with self.assertRaises(ValueConstraintError):
                await asyncio.wait_for(queued, 5)
            await asyncio.wait_for(closing, 5)
        finally:
            self.session.release.set()
            await asyncio.gather(active, queued, closing, return_exceptions=True)
        self.assertEqual(self.session.events,
                         ["send_entered", "send_drained", "close_entered", "close_drained"])

    async def test_closes_once_when_close_calls_overlap(self) -> None:
        """Given an opened session; When closes overlap; Then share one physical close."""
        await self.client.send(request())
        self.session.close_release.clear()
        first = asyncio.create_task(self.client.aclose())
        await asyncio.wait_for(self.session.close_entered.wait(), 5)
        second = asyncio.create_task(self.client.aclose())
        try:
            await turn()
            self.assertFalse(second.done())
            self.assertEqual(self.session.closes, 1)
        finally:
            self.session.close_release.set()
            await asyncio.wait_for(asyncio.gather(first, second), 5)
        await self.client.aclose()
        self.assertEqual(self.session.closes, 1)

    async def test_preserves_close_fault_when_close_waiter_is_cancelled(self) -> None:
        """Given a faulty close; When its waiter is cancelled; Then drain and expose the fault."""
        client = self.factory.create(self.factory.options_schema())
        await client.send(request())
        fault = RuntimeError("synthetic close defect")
        self.session.close_failure = fault
        self.session.close_release.clear()
        closing = asyncio.create_task(client.aclose())
        try:
            await asyncio.wait_for(self.session.close_entered.wait(), 5)
            closing.cancel("close interruption")
            await turn()
            self.assertFalse(closing.done())
            self.session.close_release.set()
            with self.assertRaises(RuntimeError) as raised:
                await asyncio.wait_for(closing, 5)
            self.assertIs(raised.exception, fault)
        finally:
            self.session.close_release.set()
            await asyncio.gather(closing, return_exceptions=True)
