import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.contracts.scheduler import PollJob
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polling import SchedulerError
from relay_engine.infrastructure.polling_scheduler import ApsPollingScheduler
from relay_engine.infrastructure.scheduler_api import EVENT_SCHEDULER_SHUTDOWN, SchedulerEvent
from tests.infrastructure.scheduler_fixture import RecordingScheduler, callbacks


class PollingSchedulerLifecycleTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sdk = RecordingScheduler()
        with patch(
            "relay_engine.infrastructure.polling_scheduler.AsyncIOScheduler", return_value=self.sdk,
        ):
            self.scheduler = ApsPollingScheduler()
        self.addAsyncCleanup(self.scheduler.aclose)

    async def test_closes_safely_when_never_started(self) -> None:
        """Given an inert scheduler; When closed twice; Then request no SDK shutdown."""
        await self.scheduler.aclose()
        await self.scheduler.aclose()

        self.assertEqual(self.sdk.shutdown_calls, 0)
        with self.assertRaises(ValueConstraintError):
            self.scheduler.start()

    async def test_waits_for_public_ack_when_sdk_shutdown_is_queued(self) -> None:
        """Given held public shutdown; When closing twice; Then both await one acknowledgement."""
        self.scheduler.start()
        self.sdk.hold_shutdown = True
        first = asyncio.create_task(self.scheduler.aclose())
        second = asyncio.create_task(self.scheduler.aclose())
        try:
            await asyncio.wait_for(self.sdk.shutdown_requested.wait(), 5)
            await callbacks()
            self.assertFalse(first.done())
            self.assertFalse(second.done())
            self.sdk.release_shutdown()
            await asyncio.wait_for(asyncio.gather(first, second), 5)
        finally:
            if self.sdk.running:
                self.sdk.release_shutdown()
            await asyncio.gather(first, second, return_exceptions=True)

        self.assertEqual(self.sdk.shutdown_calls, 1)

    async def test_preserves_ack_when_close_is_cancelled_repeatedly(self) -> None:
        """Given held shutdown; When cancelled twice; Then settle ack before cancellation."""
        self.scheduler.start()
        self.sdk.hold_shutdown = True
        close = asyncio.create_task(self.scheduler.aclose())
        try:
            await asyncio.wait_for(self.sdk.shutdown_requested.wait(), 5)
            for _ in range(2):
                close.cancel("synthetic-private-cancel")
                await callbacks()
                self.assertFalse(close.done())
            self.sdk.release_shutdown()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(close, 5)
            await self.scheduler.aclose()
        finally:
            if self.sdk.running:
                self.sdk.release_shutdown()
            await asyncio.gather(close, return_exceptions=True)

        self.assertEqual(self.sdk.shutdown_calls, 1)

    async def test_signals_fatal_when_sdk_shutdown_is_unexpected(self) -> None:
        """Given started scheduling; When SDK shutdown occurs externally; Then signal safe fatal."""
        self.scheduler.start()
        self.sdk.shutdown()

        with self.assertRaises(SchedulerError) as raised:
            await asyncio.wait_for(self.scheduler.wait_failure(), 5)

        self.assertEqual(raised.exception.code, "shutdown")
        self.assertIsNone(raised.exception.__cause__)
        await self.scheduler.aclose()
        self.assertEqual(self.sdk.shutdown_calls, 1)

    async def test_propagates_cancellation_when_failure_wait_is_cancelled(self) -> None:
        """Given no fatal signal; When its waiter is cancelled; Then propagate cancellation."""
        waiter = asyncio.create_task(self.scheduler.wait_failure())
        await callbacks()

        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter

    async def test_rejects_duplicates_when_registering_the_same_source(self) -> None:
        """Given a registered source; When added twice; Then fail before deferred SDK duplicate."""
        async def operation() -> None:
            return None

        self.scheduler.add(PollJob("alpha", 60, operation))

        with self.assertRaises(ValueConstraintError):
            self.scheduler.add(PollJob("alpha", 60, operation))

        self.scheduler.start()

    async def test_rejects_mutation_when_started_or_closed(self) -> None:
        """Given started scheduling; When adding or starting again; Then return safe errors."""
        async def operation() -> None:
            return None

        self.scheduler.start()

        with self.assertRaises(ValueConstraintError):
            self.scheduler.start()
        with self.assertRaises(ValueConstraintError):
            self.scheduler.add(PollJob("late", 60, operation))
        await self.scheduler.aclose()
        with self.assertRaises(ValueConstraintError):
            self.scheduler.add(PollJob("closed", 60, operation))

    async def test_settles_owned_collectors_when_shutdown_cancels_an_operation(self) -> None:
        """Given active callback work; When closing; Then retrieve its late error without tasks."""
        entered, cancelling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        before = asyncio.all_tasks()

        async def operation() -> None:
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelling.set()
                await release.wait()
                raise RuntimeError("synthetic-private-tail") from None

        self.addCleanup(release.set)
        self.scheduler.add(PollJob("alpha", 60, operation))
        self.scheduler.start()
        self.sdk.fire()
        await asyncio.wait_for(entered.wait(), 5)
        with self.assertLogs("apscheduler", level="DEBUG") as logs:
            close = asyncio.create_task(self.scheduler.aclose())
            try:
                await asyncio.wait_for(cancelling.wait(), 5)
                for _ in range(2):
                    close.cancel()
                    await callbacks()
                    self.assertFalse(close.done())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await close
            finally:
                release.set()
                await asyncio.gather(close, return_exceptions=True)
            await callbacks()

        self.assertNotIn("synthetic-private-tail", "\n".join(logs.output))
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_removes_listener_when_close_ack_is_received(self) -> None:
        """Given a registered shutdown listener; When closing; Then remove the owned callback."""
        self.scheduler.start()
        with patch.object(self.sdk, "remove_listener", wraps=self.sdk.remove_listener) as removed:
            await self.scheduler.aclose()

        removed.assert_called_once()
        callback = removed.call_args.args[0]
        self.assertTrue(callable(callback))
        callback(SchedulerEvent(EVENT_SCHEDULER_SHUTDOWN))
