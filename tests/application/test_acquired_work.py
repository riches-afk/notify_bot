import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError, fields, replace
from unittest.mock import patch

from relay_engine.application.acquired_work import AcquiredWork
from relay_engine.application.source_runner import SourceRunner
from relay_engine.application.source_runtime import OwnedPollingSource
from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, StorageError
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.polling import PollBinding, SourceError
from relay_engine.domain.repository import BatchCommit
from tests.application.acquired_work_fixture import AcquiredWorkFixture, ControlledAcquisition
from tests.application.polling_fixture import PollingFixture
from tests.application.source_runner_fixture import BatchSource, turn


class AcquiredWorkTests(AcquiredWorkFixture):
    async def test_commits_original_when_completion_is_absent(self) -> None:
        """Given an immutable handoff; When no completion is supplied; Then commit its original."""
        work = AcquiredWork(self.source.batch)
        for attribute in fields(work):
            with self.subTest(field=attribute.name), self.assertRaises(FrozenInstanceError):
                setattr(work, attribute.name, None)

        async def acquire(checkpoint: JsonValue) -> AcquiredWork:
            self.assertEqual(checkpoint, "before")
            return work

        await self.seed_checkpoint("before")
        runner = SourceRunner(
            self.source, self.repository, self.binding, acquire=acquire,
            backlog_soft_limit=10, backlog_hard_limit=20,
            on_committed=lambda: self.notifications.append("committed"), reporter=self.reports,
        )
        await runner.run_once()

        self.assertIs(self.repository.commits[0].batch, self.source.batch)
        self.assertEqual(self.source.checkpoints, [])
        self.assertEqual(await self.inbox.get_checkpoint("feed"), {"page": 1})

    async def test_commits_after_completion_when_fetch_deadline_has_passed(self) -> None:
        """Given acquired data; When completion crosses fetch's deadline; Then commit only later."""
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
            runner = self.acquired_runner()
            running = await self.begin(runner)
            elapsed = asyncio.Event()
            timer = asyncio.get_running_loop().call_at(deadlines[0], elapsed.set)
            try:
                await asyncio.wait_for(elapsed.wait(), 5)
                await turn()
                await self.assert_overlap_skipped(runner)

                self.assertFalse(running.done())
                self.assertEqual(self.work.cancellations, 0)
                self.assertEqual(self.work.checkpoints, [None])
                self.assertEqual(self.repository.commits, [])
                self.assertEqual(self.reports.items, [])
                self.assertIsNone(await self.inbox.get_checkpoint("feed"))
            finally:
                timer.cancel()
                self.work.release.set()
                await asyncio.wait_for(running, 5)

        self.assertIs(self.repository.commits[0].batch, self.work.selected)
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "completed")
        events = await self.inbox.list_due_events(self.now, 10)
        self.assertEqual([event.content for event in events],
                         [self.work.selected.events[0].content])
        self.assertEqual(self.notifications, ["committed"])
        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_ok")])

    async def test_holds_gate_when_selected_batch_commit_is_pending(self) -> None:
        """Given completed content; When its commit blocks; Then another tick cannot acquire."""
        self.work.release.set()
        entered = asyncio.Event()
        release = asyncio.Event()
        commit_batch = self.repository.commit_batch

        async def commit(commit: BatchCommit[DedupPolicy]) -> int:
            entered.set()
            await release.wait()
            return await commit_batch(commit)

        runner = self.acquired_runner()
        with patch.object(self.repository, "commit_batch", commit):
            running = await self.begin(runner)
            try:
                await asyncio.wait_for(entered.wait(), 5)
                await self.assert_overlap_skipped(runner)

                self.assertEqual(self.work.checkpoints, [None])
                self.assertEqual(self.notifications, [])
                self.assertEqual(self.repository.commits, [])
            finally:
                release.set()
                await asyncio.wait_for(running, 5)
        self.assertIs(self.repository.commits[0].batch, self.work.selected)
        self.assertEqual(self.notifications, ["committed"])

    async def test_observes_original_when_completion_selects_a_different_batch(self) -> None:
        """Given different batch counts; When fetching; Then diagnostics see the original count."""
        self.work.original = SourceBatch(events=())
        running = await self.begin(self.acquired_runner())

        records = self.diagnostics.drain_records()
        self.assertEqual([(item.detail.stage, item.detail.outcome,
                           item.detail.measurements.item_count) for item in records],
                         [("fetch", "started", None), ("fetch", "succeeded", 0)])
        self.work.release.set()
        await asyncio.wait_for(running, 5)

        self.assertEqual(self.repository.results, [1])

    async def test_holds_gate_until_physical_drain_when_cancelled_repeatedly(self) -> None:
        """Given a late completion fault; When repeatedly cancelled; Then drain without commit."""
        self.work.error = RuntimeError("late completion defect")
        runner = self.acquired_runner()
        before = asyncio.all_tasks()
        running = await self.begin(runner)
        running.cancel()
        await asyncio.wait_for(self.work.cancel_requested.wait(), 5)

        for _ in range(3):
            running.cancel()
            await turn()
            await self.assert_overlap_skipped(runner)
            self.assertFalse(running.done())
            self.assertFalse(self.work.finished.is_set())
            self.assertEqual(self.work.checkpoints, [None])
        self.work.release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(running, 5)

        self.assertTrue(self.work.finished.is_set())
        self.assertEqual(self.work.cancellations, 1)
        self.assertEqual(asyncio.all_tasks(), before)
        self.assertEqual(self.repository.commits, [])
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.notifications, [])
        self.work.error = None
        await runner.run_once()
        self.assertEqual(self.work.checkpoints, [None, None])
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "completed")

    async def test_propagates_identity_when_completion_raises(self) -> None:
        """Given completion faults; When completing outside fetch handling; Then propagate each."""
        self.work.release.set()
        for error in (RuntimeError("defect"), TimeoutError("unowned timeout"),
                      SourceError("request"), StorageError("full"),
                      ValueConstraintError("completion defect")):
            with self.subTest(error=type(error)):
                self.work.error = error

                with self.assertRaises(type(error)) as raised:
                    await self.acquired_runner().run_once()

                self.assertIs(raised.exception, error)
        self.assertEqual(self.repository.commits, [])
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.notifications, [])

    async def test_propagates_identity_when_selected_batch_commit_fails(self) -> None:
        """Given completed content; When storage fails; Then preserve failure with no success."""
        self.work.release.set()
        error = StorageError("full")

        async def fail(commit: BatchCommit[DedupPolicy]) -> int:
            self.assertIs(commit.batch, self.work.selected)
            raise error

        with patch.object(self.repository, "commit_batch", fail), self.assertRaises(
            StorageError,
        ) as raised:
            await self.acquired_runner().run_once()

        self.assertIs(raised.exception, error)
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.notifications, [])
        self.assertIsNone(await self.inbox.get_checkpoint("feed"))

    async def test_skips_completion_when_acquisition_deadline_expires(self) -> None:
        """Given blocked acquisition; When fetch times out; Then never complete or commit."""
        self.binding = replace(self.binding, timeout_seconds=0.1)
        self.work.acquisition_release.clear()

        await asyncio.wait_for(self.acquired_runner().run_once(), 5)

        self.assertTrue(self.work.acquiring.is_set())
        self.assertFalse(self.work.entered.is_set())
        self.assertEqual(self.repository.commits, [])
        self.assertEqual(self.reports.items, [PollingReport("feed", "fetch_timeout")])


class AcquiredPollingSessionTests(PollingFixture):
    async def test_delivers_selected_batch_when_owned_source_supplies_acquire(self) -> None:
        """Given an owned acquire callable; When scheduled; Then the session forwards it."""
        source = BatchSource()
        work = ControlledAcquisition(source.batch)
        work.release.set()

        @asynccontextmanager
        async def sources() -> AsyncIterator[tuple[OwnedPollingSource, ...]]:
            yield (OwnedPollingSource(
                source, PollBinding("feed", self.parsed.snapshot.config_hash, ExternalIdDedup()),
                1, acquire=work.acquire,
            ),)

        with patch("relay_engine.application.polling.open_source_runtime", return_value=sources()):
            async with self.scope() as session:
                running = await self.start(session)
                try:
                    await asyncio.wait_for(self.scheduler.jobs[0].operation(), 5)
                    request = await asyncio.wait_for(self.clients.clients[-1].requests.get(), 5)
                    self.assertEqual(request.content, work.selected.events[0].content)
                    self.assertEqual(await session.repository.get_checkpoint("feed"), "completed")
                    self.assertEqual(source.checkpoints, [])
                    self.assertEqual(work.checkpoints, [None])
                finally:
                    session.stop()
                    await asyncio.wait_for(running, 5)
