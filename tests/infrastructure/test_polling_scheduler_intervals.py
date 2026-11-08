import asyncio
from datetime import UTC, datetime, timedelta
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.contracts.scheduler import PollingScheduler, PollJob
from relay_engine.infrastructure.polling_scheduler import ApsPollingScheduler
from relay_engine.infrastructure.scheduler_api import (
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
    JobSubmissionEvent,
    SchedulerEvent,
)
from tests.infrastructure.scheduler_fixture import RecordingScheduler, callbacks


class PollingSchedulerIntervalTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sdk = RecordingScheduler()
        with patch(
            "relay_engine.infrastructure.polling_scheduler.AsyncIOScheduler", return_value=self.sdk,
        ):
            self.scheduler = ApsPollingScheduler()
        self.addAsyncCleanup(self.scheduler.aclose)

    async def test_stays_inert_when_constructed_and_jobs_added(self) -> None:
        """Given registered work; When yielding before start; Then create no task or operation."""
        before = asyncio.all_tasks()
        called = asyncio.Event()

        async def operation() -> None:
            called.set()

        port: PollingScheduler = self.scheduler
        port.add(PollJob("alpha", 11, operation))
        await callbacks()

        self.assertFalse(called.is_set())
        self.assertFalse(self.sdk.running)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_runs_native_async_jobs_when_each_source_becomes_due(self) -> None:
        """Given two source intervals; When both become due; Then await each native operation."""
        seen: list[str] = []
        done = asyncio.Event()

        async def alpha() -> None:
            seen.append("alpha")
            if len(seen) == 2:
                done.set()

        async def beta() -> None:
            seen.append("beta")
            if len(seen) == 2:
                done.set()

        self.scheduler.add(PollJob("alpha", 17, alpha))
        self.scheduler.add(PollJob("beta", 23, beta))
        self.scheduler.start()
        self.sdk.fire(0)
        self.sdk.fire(1)
        await asyncio.wait_for(done.wait(), 5)
        self.scheduler.pause()

        self.assertCountEqual(seen, ["alpha", "beta"])

    async def test_delays_first_run_when_started_without_immediate_override(self) -> None:
        """Given a configured interval; When starting; Then schedule one interval in the future."""
        called = asyncio.Event()

        async def operation() -> None:
            called.set()

        before = datetime.now(UTC)
        self.scheduler.add(PollJob("alpha", 37, operation))
        self.scheduler.start()
        await callbacks()

        job = self.sdk.jobs[0]
        assert job.next_run_time is not None
        self.assertGreaterEqual(job.next_run_time, before + timedelta(seconds=37))
        self.assertEqual(job.trigger.interval, timedelta(seconds=37))
        self.assertIsNone(job.trigger.jitter)
        self.assertFalse(called.is_set())

    async def test_skips_overlap_when_another_source_can_still_run(self) -> None:
        """Given one blocked source; When due again beside another; Then skip only its overlap."""
        entered, release, independent = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = 0

        async def blocked() -> None:
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()

        async def other() -> None:
            independent.set()

        self.addCleanup(release.set)
        self.scheduler.add(PollJob("blocked", 60, blocked))
        self.scheduler.add(PollJob("other", 60, other))
        self.scheduler.start()
        self.sdk.fire(0)
        await asyncio.wait_for(entered.wait(), 5)

        async def due_again() -> None:
            self.sdk.fire(0)
            self.sdk.fire(1)

        await self.sdk.event(EVENT_JOB_MAX_INSTANCES, due_again)
        await asyncio.wait_for(independent.wait(), 5)
        self.scheduler.pause()
        release.set()
        self.assertEqual(calls, 1)

    async def test_keeps_active_operation_when_pause_blocks_new_work(self) -> None:
        """Given active work; When paused with another due; Then finish without fresh work."""
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        fresh = asyncio.Event()

        async def active() -> None:
            entered.set()
            await release.wait()
            finished.set()

        async def other() -> None:
            fresh.set()

        self.addCleanup(release.set)
        self.scheduler.add(PollJob("active", 60, active))
        self.scheduler.add(PollJob("other", 60, other))
        self.scheduler.start()
        self.sdk.fire(0)
        await asyncio.wait_for(entered.wait(), 5)

        self.scheduler.pause()
        self.sdk.fire(1)
        await callbacks()
        self.assertFalse(finished.is_set())
        release.set()
        await asyncio.wait_for(finished.wait(), 5)
        self.assertFalse(fresh.is_set())

    async def test_coalesces_when_several_intervals_are_overdue(self) -> None:
        """Given overdue intervals; When processed once; Then submit only the latest run."""
        calls = 0
        submitted: list[JobSubmissionEvent] = []

        async def operation() -> None:
            nonlocal calls
            calls += 1

        def record(event: SchedulerEvent) -> None:
            self.assertIsInstance(event, JobSubmissionEvent)
            if isinstance(event, JobSubmissionEvent):
                submitted.append(event)

        self.scheduler.add(PollJob("alpha", 60, operation))
        self.scheduler.start()
        self.sdk.add_listener(record, EVENT_JOB_SUBMITTED)
        self.addCleanup(self.sdk.remove_listener, record)

        async def backlog() -> None:
            self.sdk.fire(age_seconds=180.1)

        await self.sdk.event(EVENT_JOB_EXECUTED, backlog)
        self.scheduler.pause()
        self.assertEqual(calls, 1)
        self.assertEqual(len(submitted), 1)
        self.assertEqual(len(submitted[0].scheduled_run_times), 1)

    async def test_discards_stale_run_when_misfire_grace_is_exceeded(self) -> None:
        """Given one stale occurrence; When the executor sees it; Then skip without a burst."""
        called = asyncio.Event()

        async def operation() -> None:
            called.set()

        self.scheduler.add(PollJob("alpha", 60, operation))
        self.scheduler.start()

        async def stale() -> None:
            self.sdk.fire(age_seconds=2)

        await self.sdk.event(EVENT_JOB_MISSED, stale)
        self.scheduler.pause()
        self.assertFalse(called.is_set())
