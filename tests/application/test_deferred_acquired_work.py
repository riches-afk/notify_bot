import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import TextContent
from relay_engine.domain.polling import SourceError, SourceFinalizationError
from tests.application.deferred_acquired_work_fixture import (
    ControlledDeferredAcquisition,
    DeferredAcquiredWorkFixture,
)
from tests.application.source_runner_fixture import turn


class DeferredAcquiredWorkTests(DeferredAcquiredWorkFixture):
    async def test_commits_only_finalized_batch_when_acquisition_has_no_original(self) -> None:
        """Given unrendered observations; When completion is pending; Then admit nothing early."""
        await self.seed_checkpoint("before")
        runner = self.deferred_runner()

        running = await self.begin(runner)
        try:
            self.assertEqual(self.repository.commits, [])
            self.assertEqual(await self.inbox.list_due_events(self.now, 10), ())
            self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
            self.assertEqual(self.notifications, [])
            self.assertEqual(self.reports.items, [])
            await runner.run_once()
            self.assertEqual(self.work.checkpoints, ["before"])
        finally:
            self.work.release.set()
            await asyncio.wait_for(running, 5)

        events = await self.inbox.list_due_events(self.now, 10)
        self.assertEqual([event.content for event in events],
                         [TextContent(text="finalized digest")])
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "finalized")
        self.assertEqual(self.repository.results, [1])
        self.assertEqual(self.source.checkpoints, [])
        self.assertEqual(self.notifications, ["committed"])
        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_ok")])

    async def test_observes_actual_count_when_preparation_has_not_rendered_events(self) -> None:
        """Given zero or three observations; When unrendered; Then report their actual count."""
        for observations, count, reason in (((), 0, "empty"), (("a", "b", "c"), 3, None)):
            with self.subTest(count=count):
                self.work = ControlledDeferredAcquisition(observations)

                running = await self.begin(self.deferred_runner())
                try:
                    records = self.diagnostics.drain_records()
                    self.assertEqual([
                        (item.detail.stage, item.detail.outcome, item.detail.reason,
                         item.detail.measurements.item_count) for item in records
                    ], [("fetch", "started", None, None), ("fetch", "succeeded", reason, count)])
                finally:
                    self.work.release.set()
                    await asyncio.wait_for(running, 5)
                    self.diagnostics.drain_records()

    async def test_reports_poll_failed_when_deferred_completion_exceeds_budget(self) -> None:
        """Given a saved cursor; When completion raises limit; Then retain durable state."""
        await self.seed_checkpoint("before")
        self.work.error = SourceFinalizationError()
        self.work.release.set()

        await self.deferred_runner().run_once()

        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_failed", "limit")])
        self.assertEqual(self.repository.commits, [])
        self.assertEqual(await self.inbox.list_due_events(self.now, 10), ())
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(self.notifications, [])

    async def test_propagates_identity_when_deferred_completion_faults(self) -> None:
        """Given deferred work; When completion faults unexpectedly; Then preserve its identity."""
        await self.seed_checkpoint("before")
        self.work.release.set()
        errors = (RuntimeError("completion defect"), TimeoutError("unowned timeout"),
                  StorageError("full"), ValueConstraintError("completion defect"),
                  SourceError("request"), SourceError("limit"))

        for error in errors:
            with self.subTest(error=type(error)):
                self.work.error = error
                with self.assertRaises(type(error)) as raised:
                    await self.deferred_runner().run_once()
                self.assertIs(raised.exception, error)

        self.assertEqual(self.repository.commits, [])
        self.assertEqual(await self.inbox.list_due_events(self.now, 10), ())
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.notifications, [])

    async def test_propagates_cancellation_after_drain_when_completion_later_exceeds_budget(
        self,
    ) -> None:
        """Given a late limit fault; When cancelled twice; Then drain and raise cancellation."""
        await self.seed_checkpoint("before")
        self.work.error = SourceFinalizationError()
        runner = self.deferred_runner()
        running = await self.begin(runner)

        running.cancel()
        await asyncio.wait_for(self.work.cancel_requested.wait(), 5)
        running.cancel()
        await turn()
        await runner.run_once()
        self.assertFalse(running.done())
        self.assertFalse(self.work.finished.is_set())
        self.assertEqual(self.work.checkpoints, ["before"])
        self.work.release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(running, 5)

        self.assertTrue(self.work.finished.is_set())
        self.assertEqual(self.repository.commits, [])
        self.assertEqual(await self.inbox.list_due_events(self.now, 10), ())
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.notifications, [])

    async def test_commits_when_deferred_completion_outlasts_acquisition_deadline(self) -> None:
        """Given deferred work; When fetch's deadline passes; Then commit after completion."""
        self.binding = replace(self.binding, timeout_seconds=0.1)
        deadlines: list[float] = []
        timeout = asyncio.timeout

        def capture(seconds: float) -> asyncio.Timeout:
            deadline = timeout(seconds)
            when = deadline.when()
            assert when is not None
            deadlines.append(when)
            return deadline

        with patch("relay_engine.application.source_runner.asyncio.timeout", capture):
            running = await self.begin(self.deferred_runner())
            elapsed = asyncio.Event()
            timer = asyncio.get_running_loop().call_at(deadlines[0], elapsed.set)
            try:
                await asyncio.wait_for(elapsed.wait(), 5)
                await turn()
                self.assertFalse(running.done())
                self.assertFalse(self.work.cancel_requested.is_set())
                self.assertEqual(self.repository.commits, [])
                self.assertEqual(self.reports.items, [])
            finally:
                timer.cancel()
                self.work.release.set()
                await asyncio.wait_for(running, 5)

        events = await self.inbox.list_due_events(self.now, 10)
        self.assertEqual([event.content for event in events],
                         [TextContent(text="finalized digest")])
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "finalized")
        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_ok")])
