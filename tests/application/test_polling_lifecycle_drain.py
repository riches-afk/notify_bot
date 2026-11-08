import asyncio
from unittest.mock import patch

from relay_engine.application.delivery_dispatcher import DeliveryDispatcher
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.models import DeliveryRequest, SendResult
from relay_engine.domain.repository import BatchCommit
from tests.application.dispatcher_fixture import DispatchClient
from tests.application.polling_fixture import PollingFixture, turn


class PollingDrainTests(PollingFixture):
    async def test_overlaps_dispatcher_grace_when_source_and_send_are_both_draining(self) -> None:
        """Given held fetch and send; When shared grace ends; Then cancel both, retaining owners."""
        before = asyncio.all_tasks()
        deadline, grace_entered = asyncio.Event(), asyncio.Event()
        dispatch_closing, send_entered = asyncio.Event(), asyncio.Event()
        send_cancelled, send_release = asyncio.Event(), asyncio.Event()
        close_calls: list[DeliveryDispatcher] = []
        budgets: list[float] = []
        original_close = DeliveryDispatcher.aclose

        async def close(dispatcher: DeliveryDispatcher) -> None:
            close_calls.append(dispatcher)
            dispatch_closing.set()
            await original_close(dispatcher)

        async def send(client: DispatchClient, request: DeliveryRequest) -> SendResult:
            client.sent.append(request)
            send_entered.set()
            try:
                await send_release.wait()
            except asyncio.CancelledError:
                send_cancelled.set()
                await send_release.wait()
                raise
            return SendResult()

        async def grace(
            pending: set[asyncio.Future[None]], **options: float,
        ) -> tuple[set[asyncio.Future[None]], set[asyncio.Future[None]]]:
            budgets.append(options["timeout"])
            grace_entered.set()
            await deadline.wait()
            return await asyncio.wait(pending, timeout=0)

        with (
            patch.object(DeliveryDispatcher, "aclose", close),
            patch.object(DispatchClient, "send", send),
            patch("relay_engine.application.polling_lifecycle.wait", grace),
        ):
            async with self.scope() as session:
                running = await self.start(session)
                source = self.sources.sources[0]
                callback: asyncio.Task[None] | None = None
                closing: asyncio.Task[None] | None = None
                try:
                    await self.scheduler.jobs[0].operation()
                    await asyncio.wait_for(send_entered.wait(), 5)
                    source.release.clear()
                    source.entered.clear()
                    callback = asyncio.create_task(self.scheduler.jobs[0].operation())
                    await asyncio.wait_for(source.entered.wait(), 5)

                    session.stop()
                    await asyncio.wait_for(grace_entered.wait(), 5)
                    await asyncio.wait_for(dispatch_closing.wait(), 5)
                    self.assertFalse(send_cancelled.is_set())
                    deadline.set()
                    await asyncio.wait_for(source.cancelled.wait(), 5)
                    await asyncio.wait_for(send_cancelled.wait(), 5)
                    closing = asyncio.create_task(session.aclose())
                    await turn()
                    for _ in range(3):
                        closing.cancel()
                        await turn()
                        self.assertFalse(closing.done())
                    self.assertFalse(running.done())
                    self.assertFalse(source.closed)
                    self.assertFalse(self.clients.clients[0].closed)
                    self.assertEqual(len(close_calls), 1)
                    self.assertIsNotNone(await session.repository.load_snapshot(
                        self.parsed.snapshot.config_hash,
                    ))
                finally:
                    deadline.set()
                    source.release.set()
                    send_release.set()
                    if callback is not None:
                        await asyncio.gather(callback, return_exceptions=True)
                    await asyncio.wait_for(running, 5)
                    if closing is not None:
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(closing, 5)

        self.assertEqual(len(budgets), 1)
        self.assertEqual(len(close_calls), 1)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_drains_queued_commit_when_context_exit_is_cancelled_repeatedly(self) -> None:
        """Given a held commit return; When exiting; Then cancellation leaves its checkpoint."""
        before = asyncio.all_tasks()
        entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        deadline = asyncio.Event()
        context = self.scope()
        session = await context.__aenter__()
        original = session.repository.commit_batch

        async def commit(batch: BatchCommit[DedupPolicy]) -> int:
            inserted = await original(batch)
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                raise
            return inserted

        async def grace(
            pending: set[asyncio.Future[None]], **options: float,
        ) -> tuple[set[asyncio.Future[None]], set[asyncio.Future[None]]]:
            await deadline.wait()
            return await asyncio.wait(pending, timeout=0)

        running = await self.start(session)
        callback: asyncio.Task[None] | None = None
        closing: asyncio.Task[bool | None] | None = None
        with (
            patch.object(session.repository, "commit_batch", commit),
            patch("relay_engine.application.polling_lifecycle.wait", grace),
        ):
            try:
                callback = asyncio.create_task(self.scheduler.jobs[0].operation())
                await asyncio.wait_for(entered.wait(), 5)
                closing = asyncio.create_task(context.__aexit__(None, None, None))
                deadline.set()
                await asyncio.wait_for(cancelled.wait(), 5)
                for _ in range(3):
                    closing.cancel()
                    await turn()
                    self.assertFalse(closing.done())
                    self.assertFalse(self.sources.sources[0].closed)
                    self.assertFalse(self.clients.clients[0].closed)
                    self.assertEqual(await session.repository.get_checkpoint("feed"), "next-page")
            finally:
                deadline.set()
                release.set()
                if callback is not None:
                    await asyncio.gather(callback, return_exceptions=True)
                await asyncio.wait_for(running, 5)
                if closing is not None:
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(closing, 5)
                else:
                    await context.__aexit__(None, None, None)

        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)
