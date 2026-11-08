import asyncio
from unittest.mock import patch

from relay_engine.application.delivery_dispatcher import DeliveryDispatcher
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.models import DeliveryRequest, SendResult
from relay_engine.domain.repository import BatchCommit
from tests.application.dispatcher_fixture import DispatchClient, turn
from tests.application.streaming_fixture import StreamingFixture
from tests.application.ws_supervisor_fixture import batch


class StreamingDrainTests(StreamingFixture):
    async def test_shares_grace_when_stream_commit_and_send_are_both_draining(self) -> None:
        """Given held stream commit and send; When grace expires; Then drain with owners live."""
        self.iterator.steps.append(batch("held"))
        entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        send_entered, send_cancelled = asyncio.Event(), asyncio.Event()
        send_release, deadline, grace_entered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        budgets: list[float] = []
        closes: list[DeliveryDispatcher] = []
        before = asyncio.all_tasks()
        original_close = DeliveryDispatcher.aclose
        context = self.scope()
        session = await context.__aenter__()
        original_commit = session.repository.commit_batch

        async def commit(value: BatchCommit[DedupPolicy]) -> int:
            inserted = await original_commit(value)
            if value.source_id == "live":
                entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    await release.wait()
                    raise
            return inserted

        async def send(client: DispatchClient, request: DeliveryRequest) -> SendResult:
            send_entered.set()
            try:
                await send_release.wait()
            except asyncio.CancelledError:
                send_cancelled.set()
                await send_release.wait()
                raise
            return SendResult()

        async def close(dispatcher: DeliveryDispatcher) -> None:
            closes.append(dispatcher)
            await original_close(dispatcher)

        async def grace(
            pending: set[asyncio.Future[None]], **options: float,
        ) -> tuple[set[asyncio.Future[None]], set[asyncio.Future[None]]]:
            budgets.append(options["timeout"])
            grace_entered.set()
            await deadline.wait()
            return await asyncio.wait(pending, timeout=0)

        closing: asyncio.Task[bool | None] | None = None
        running: asyncio.Task[None] | None = None
        with (patch.object(session.repository, "commit_batch", commit),
              patch.object(DispatchClient, "send", send),
              patch.object(DeliveryDispatcher, "aclose", close),
              patch("relay_engine.application.polling_lifecycle.wait", grace)):
            try:
                running = await self.start(session)
                await asyncio.wait_for(entered.wait(), 5)
                await asyncio.wait_for(send_entered.wait(), 5)

                closing = asyncio.create_task(context.__aexit__(None, None, None))
                await asyncio.wait_for(grace_entered.wait(), 5)
                self.assertFalse(cancelled.is_set())
                self.assertFalse(send_cancelled.is_set())
                deadline.set()
                await asyncio.wait_for(cancelled.wait(), 5)
                await asyncio.wait_for(send_cancelled.wait(), 5)
                for _ in range(3):
                    closing.cancel()
                    await turn()
                    self.assertFalse(closing.done())
                    self.assertFalse(self.stream.closed)
                    self.assertFalse(self.clients.clients[0].closed)
                    self.assertIsNotNone(await session.repository.load_snapshot(
                        self.parsed.snapshot.config_hash,
                    ))
            finally:
                deadline.set()
                release.set()
                send_release.set()
                session.stop()
                if running is not None:
                    await asyncio.wait_for(running, 5)
                if closing is not None:
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(closing, 5)
                else:
                    await context.__aexit__(None, None, None)

        self.assertEqual(len(budgets), 1)
        self.assertEqual(len(closes), 1)
        self.assertTrue(self.stream.closed)
        self.assertTrue(self.iterator.closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_drains_iterator_when_shutdown_is_repeatedly_cancelled(self) -> None:
        """Given an admitted iterator tail; When shutdown is cancelled; Then keep resources live."""
        self.iterator.drain = True
        before = asyncio.all_tasks()
        async with self.scope() as session:
            running = await self.start(session)
            await asyncio.wait_for(self.iterator.idle.wait(), 5)
            session.stop()
            await asyncio.wait_for(self.iterator.cancelled.wait(), 5)
            closing = asyncio.create_task(session.aclose())
            try:
                await turn()
                for _ in range(3):
                    closing.cancel()
                    await turn()
                    self.assertFalse(closing.done())
                    self.assertFalse(self.stream.closed)
                    self.assertFalse(self.clients.clients[0].closed)
                self.assertEqual(self.iterator.cancellations, 1)
            finally:
                self.iterator.release.set()
                await asyncio.wait_for(running, 5)
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(closing, 5)

        self.assertTrue(self.iterator.closed)
        self.assertEqual(asyncio.all_tasks(), before)
