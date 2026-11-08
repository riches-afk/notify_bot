import asyncio
import gc
from dataclasses import replace
from unittest.mock import patch

from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.models import JsonValue
from tests.application.source_runner_fixture import (
    DrainingSource,
    SourceRunnerFixture,
    turn,
)


class SourceRunnerCancellationTests(SourceRunnerFixture):
    async def test_skips_overlap_when_the_first_cycle_is_counting_backlog(self) -> None:
        """Given a blocked backlog read; When ticks overlap; Then they skip without catchup."""
        entered = asyncio.Event()
        release = asyncio.Event()
        original = self.repository.count_backlog
        checks: list[str] = []

        async def count() -> int:
            checks.append("entered")
            entered.set()
            await release.wait()
            return await original()

        runner = self.runner()
        with patch.object(self.repository, "count_backlog", count):
            running = asyncio.create_task(runner.run_once())
            try:
                await asyncio.wait_for(entered.wait(), 5)

                await asyncio.wait_for(runner.run_once(), 5)
                await asyncio.wait_for(runner.run_once(), 5)

                self.assertEqual(checks, ["entered"])
            finally:
                release.set()
                await asyncio.wait_for(running, 5)
        self.assertEqual(len(self.source.checkpoints), 1)

    async def test_skips_overlap_when_checkpoint_read_is_blocked(self) -> None:
        """Given a blocked cursor read; When another tick arrives; Then it never queues a fetch."""
        entered = asyncio.Event()
        release = asyncio.Event()
        original = self.repository.get_checkpoint

        async def checkpoint(source_id: str) -> JsonValue:
            entered.set()
            await release.wait()
            return await original(source_id)

        runner = self.runner()
        with patch.object(self.repository, "get_checkpoint", checkpoint):
            running = asyncio.create_task(runner.run_once())
            try:
                await asyncio.wait_for(entered.wait(), 5)

                await asyncio.wait_for(runner.run_once(), 5)

                self.assertEqual(self.repository.calls, ["backlog"])
            finally:
                release.set()
                await asyncio.wait_for(running, 5)
        self.assertEqual(len(self.source.checkpoints), 1)

    async def test_allows_independent_runner_when_another_fetch_is_blocked(self) -> None:
        """Given one blocked Source; When another runner polls; Then only its own gate applies."""
        source = DrainingSource()
        runner = self.runner(source)
        running = asyncio.create_task(runner.run_once())
        try:
            await asyncio.wait_for(source.entered.wait(), 5)

            await asyncio.wait_for(runner.run_once(), 5)
            binding = replace(self.binding, source_id="other")
            await asyncio.wait_for(self.runner(binding=binding).run_once(), 5)

            self.assertEqual(len(source.checkpoints), 1)
            self.assertEqual(await self.inbox.get_checkpoint("other"), {"page": 1})
            self.assertFalse(running.done())
        finally:
            source.release.set()
            await asyncio.wait_for(running, 5)

    async def test_keeps_gate_until_fetch_drains_when_cancelled_repeatedly(self) -> None:
        """Given a late physical defect; When cancelled repeatedly; Then drain before releasing."""
        source = DrainingSource()
        source.late_error = RuntimeError("late private defect")
        runner = self.runner(source)
        diagnostics: list[str] = []
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()

        loop.set_exception_handler(
            lambda _loop, context: diagnostics.append(str(context.get("message"))),
        )
        before = asyncio.all_tasks()
        running = asyncio.create_task(runner.run_once())
        try:
            await asyncio.wait_for(source.entered.wait(), 5)
            running.cancel()
            await asyncio.wait_for(source.cancel_requested.wait(), 5)

            for _ in range(3):
                running.cancel()
                await turn()
                await asyncio.wait_for(runner.run_once(), 5)
                self.assertFalse(running.done())
                self.assertEqual(len(source.checkpoints), 1)
            source.release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(running, 5)
            gc.collect()
            await turn()
            self.assertEqual(asyncio.all_tasks(), before)
            self.assertEqual(diagnostics, [])
        finally:
            source.release.set()
            await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), 5)
            loop.set_exception_handler(previous)
        self.assertEqual(source.cancellations, 1)
        self.assertEqual(self.repository.commits, [])
        self.assertEqual(self.reports.items, [])
        source.late_error = None
        await runner.run_once()
        self.assertEqual(source.checkpoints, [None, None])
        self.assertEqual(await self.inbox.get_checkpoint("feed"), {"page": 1})

    async def test_finishes_admitted_cycle_when_stop_blocks_future_ticks(self) -> None:
        """Given an admitted fetch; When stopped; Then its batch may commit but no new tick runs."""
        source = DrainingSource()
        runner = self.runner(source)
        running = asyncio.create_task(runner.run_once())
        try:
            await asyncio.wait_for(source.entered.wait(), 5)

            runner.stop()
            await runner.run_once()

            self.assertFalse(running.done())
        finally:
            source.release.set()
            await asyncio.wait_for(running, 5)
        self.assertEqual(await self.inbox.get_checkpoint("feed"), {"page": 1})
        self.assertEqual(len(source.checkpoints), 1)
        self.assertFalse(source.closed)

    async def test_reports_timeout_after_physical_drain_when_fetch_deadline_expires(self) -> None:
        """Given a late fetch result; When its deadline expires; Then discard it after draining."""
        await self.seed_checkpoint("before")
        source = DrainingSource()
        source.late_error = TimeoutError("late transport failure")
        runner = self.runner(source)
        deadlines: list[asyncio.Timeout] = []
        original_timeout = asyncio.timeout

        def timeout(seconds: float) -> asyncio.Timeout:
            deadline = original_timeout(seconds)
            deadlines.append(deadline)
            return deadline

        with patch("relay_engine.application.source_runner.asyncio.timeout", timeout):
            running = asyncio.create_task(runner.run_once())
            try:
                await asyncio.wait_for(source.entered.wait(), 5)

                deadlines[0].reschedule(asyncio.get_running_loop().time())
                await asyncio.wait_for(source.cancel_requested.wait(), 5)
                await asyncio.wait_for(runner.run_once(), 5)

                self.assertFalse(running.done())
                self.assertEqual(self.reports.items, [])
                self.assertEqual(len(source.checkpoints), 1)
            finally:
                source.release.set()
                await asyncio.wait_for(running, 5)
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(self.repository.commits, [])
        self.assertEqual(self.reports.items, [PollingReport("feed", "fetch_timeout")])

    async def test_propagates_external_cancel_when_deadline_drain_is_already_active(self) -> None:
        """Given an expired deadline draining fetch; When externally cancelled; Then cancel wins."""
        source = DrainingSource()
        runner = self.runner(source)
        deadlines: list[asyncio.Timeout] = []
        original_timeout = asyncio.timeout

        def timeout(seconds: float) -> asyncio.Timeout:
            deadline = original_timeout(seconds)
            deadlines.append(deadline)
            return deadline

        with patch("relay_engine.application.source_runner.asyncio.timeout", timeout):
            running = asyncio.create_task(runner.run_once())
            try:
                await asyncio.wait_for(source.entered.wait(), 5)
                deadlines[0].reschedule(asyncio.get_running_loop().time())
                await asyncio.wait_for(source.cancel_requested.wait(), 5)

                running.cancel()
                await turn()
                self.assertFalse(running.done())
            finally:
                source.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.repository.commits, [])
