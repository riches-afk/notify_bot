import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.llm import LlmError
from tests.application.polymarket_concurrency_fixture import (
    AdvancingClock,
    ConcurrentService,
    FalsyFault,
    settle_concurrent,
)
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    ORIGINAL_FIRST,
    ORIGINAL_SECOND,
    ORIGINAL_THIRD,
    REPLIES,
    SHORT_BLOCKS,
    assert_expected_batch,
    observation,
)
from tests.application.polymarket_summary_llm_fixture import Reports, reply
from tests.application.source_runner_fixture import turn


class PolymarketSummaryConcurrencyDrainTests(IsolatedAsyncioTestCase):
    async def test_holds_slots_through_drain_when_queued_parent_needs_a_fresh_timeout(self) -> None:
        # Given two admitted parents and a third queued behind their physical lifetimes.
        service, reports = ConcurrentService(), Reports()
        loop = asyncio.get_running_loop()
        clock = AdvancingClock(loop.time)
        before = asyncio.all_tasks()
        with patch.object(loop, "time", clock.time):
            running = asyncio.create_task(shorten_observation(
                observation(), service, system_prompt="test instruction", node="summary",
                timeout_seconds=60, source_id="feed", reporter=reports, max_concurrency=2,
            ))
            self.addAsyncCleanup(settle_concurrent, service, running)
            await asyncio.wait_for(asyncio.gather(*(
                service.parents[i].entered.wait() for i in (0, 1)
            )), 5)
            # When both local deadlines expire but the cancelled calls cannot finish yet.
            clock.elapsed = 61.0
            await asyncio.wait_for(asyncio.gather(*(
                service.parents[i].cancel_requested.wait() for i in (0, 1)
            )), 5)
            await asyncio.wait_for(turn(), 5)
            self.assertEqual(sorted(service.active), [0, 1])
            self.assertFalse(service.parents[2].entered.is_set())
            self.assertFalse(running.done())
            self.assertEqual(reports.items, [])
            service.parents[0].release.set()
            await asyncio.wait_for(service.parents[2].entered.wait(), 5)
            # Then one drained slot admits the queued parent with an entire new budget.
            self.assertTrue(service.parents[0].finished.is_set())
            self.assertEqual(sorted(service.active), [1, 2])
            clock.elapsed += 59.0
            await asyncio.wait_for(turn(), 5)
            self.assertFalse(service.parents[2].cancel_requested.is_set())
            service.parents[2].release.set()
            await asyncio.wait_for(service.parents[2].finished.wait(), 5)
            self.assertFalse(running.done())
            service.parents[1].release.set()
            result = await asyncio.wait_for(running, 5)
        assert_expected_batch(result, "\n\n".join((
            HEADER, ORIGINAL_FIRST, ORIGINAL_SECOND, SHORT_BLOCKS[2],
        )))
        self.assertEqual(len(reports.items), 2)
        self.assertEqual({
            (item.detail.parent_slot, item.detail.failure_code, item.detail.child_count)
            for item in reports.items if item.detail is not None
        }, {(1, "call_timeout", 2), (2, "call_timeout", 0)})
        self.assertEqual(service.peak, 2)
        self.assertEqual(service.active, [])
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_first_fault_when_siblings_drain_and_admission_stops(self) -> None:
        # Given a falsy programming fault or foreign timeout and a later sibling cleanup fault.
        faults = (FalsyFault("first parent defect"), TimeoutError("foreign parent timeout"))
        for fault in faults:
            with self.subTest(fault=type(fault).__name__):
                service = ConcurrentService((
                    fault, RuntimeError("late sibling drain defect"), reply(REPLIES[2]),
                ))
                reports = Reports()
                before = asyncio.all_tasks()
                running = asyncio.create_task(shorten_observation(
                    observation(), service, system_prompt="test instruction", node="summary",
                    timeout_seconds=60, source_id="feed", reporter=reports, max_concurrency=2,
                ))
                self.addAsyncCleanup(settle_concurrent, service, running)
                await asyncio.wait_for(asyncio.gather(*(
                    service.parents[i].entered.wait() for i in (0, 1)
                )), 5)
                # When one fault is observed while its cancelled sibling is still draining.
                service.parents[0].release.set()
                await asyncio.wait_for(service.parents[1].cancel_requested.wait(), 5)
                running.cancel()
                await asyncio.wait_for(turn(), 5)
                self.assertFalse(running.done())
                self.assertFalse(service.parents[1].finished.is_set())
                self.assertFalse(service.parents[2].entered.is_set())
                self.assertEqual(reports.items, [])
                service.parents[1].release.set()
                with self.assertRaises(type(fault)) as raised:
                    await asyncio.wait_for(running, 5)
                # Then the first exception retains identity after drain and caller cancellation.
                self.assertIs(raised.exception, fault)
                self.assertEqual(service.active, [])
                self.assertEqual(service.peak, 2)
                self.assertFalse(service.parents[2].entered.is_set())
                self.assertEqual(reports.items, [])
                self.assertEqual(asyncio.all_tasks(), before)

    async def test_keeps_completed_patch_when_rank_buffering_outlasts_its_budget(self) -> None:
        # Given a middle parent that completes while its predecessor remains blocked.
        service, reports = ConcurrentService(), Reports()
        loop = asyncio.get_running_loop()
        clock = AdvancingClock(loop.time)
        with patch.object(loop, "time", clock.time):
            running = asyncio.create_task(shorten_observation(
                observation(), service, system_prompt="test instruction", node="summary",
                timeout_seconds=60, source_id="feed", reporter=reports, max_concurrency=2,
            ))
            self.addAsyncCleanup(settle_concurrent, service, running)
            await asyncio.wait_for(asyncio.gather(*(
                service.parents[i].entered.wait() for i in (0, 1)
            )), 5)
            service.parents[1].release.set()
            await asyncio.wait_for(service.parents[2].entered.wait(), 5)
            # When the other calls expire after the middle completion has been buffered.
            clock.elapsed = 61.0
            await asyncio.wait_for(asyncio.gather(*(
                service.parents[i].cancel_requested.wait() for i in (0, 2)
            )), 5)
            service.parents[0].release.set()
            service.parents[2].release.set()
            result = await asyncio.wait_for(running, 5)
        # Then rank buffering consumes none of the completed parent's integration budget.
        assert_expected_batch(result, "\n\n".join((
            HEADER, ORIGINAL_FIRST, SHORT_BLOCKS[1], ORIGINAL_THIRD,
        )))
        self.assertEqual(len(reports.items), 2)
        self.assertEqual({item.detail.parent_slot for item in reports.items
                          if item.detail is not None}, {1, 3})

    async def test_drains_siblings_when_ordered_fallback_reporting_raises(self) -> None:
        # Given an observer fault while another admitted parent still owns physical work.
        fault = FalsyFault("observer defect")

        class BrokenReports(Reports):
            def emit(self, report: PollingReport) -> None:
                super().emit(report)
                raise fault

        reports = BrokenReports()
        service = ConcurrentService((
            LlmError("provider_error"), RuntimeError("late cleanup defect"), reply(REPLIES[2]),
        ))
        before = asyncio.all_tasks()
        running = asyncio.create_task(shorten_observation(
            observation(), service, system_prompt="test instruction", node="summary",
            timeout_seconds=60, source_id="feed", reporter=reports, max_concurrency=2,
        ))
        self.addAsyncCleanup(settle_concurrent, service, running)
        await asyncio.wait_for(asyncio.gather(*(
            service.parents[i].entered.wait() for i in (0, 1)
        )), 5)
        # When reporting the first parent's expected failure raises an unexpected fault.
        service.parents[0].release.set()
        await asyncio.wait_for(service.parents[1].cancel_requested.wait(), 5)
        self.assertFalse(running.done())
        self.assertFalse(service.parents[2].entered.is_set())
        service.parents[1].release.set()
        with self.assertRaises(FalsyFault) as raised:
            await asyncio.wait_for(running, 5)
        # Then the observer's identity wins over the later cleanup fault after full drain.
        self.assertIs(raised.exception, fault)
        self.assertEqual(len(reports.items), 1)
        self.assertEqual(service.active, [])
        self.assertFalse(service.parents[2].entered.is_set())
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_drains_all_active_calls_when_external_cancellation_is_repeated(self) -> None:
        # Given two active calls, including the case where both owned deadlines already expired.
        for timed_out in (False, True):
            with self.subTest(timed_out=timed_out):
                service, reports = ConcurrentService(), Reports()
                loop = asyncio.get_running_loop()
                clock = AdvancingClock(loop.time)
                before = asyncio.all_tasks()
                with patch.object(loop, "time", clock.time):
                    running = asyncio.create_task(shorten_observation(
                        observation(), service, system_prompt="test instruction", node="summary",
                        timeout_seconds=60, source_id="feed", reporter=reports, max_concurrency=2,
                    ))
                    self.addAsyncCleanup(settle_concurrent, service, running)
                    await asyncio.wait_for(asyncio.gather(*(
                        service.parents[i].entered.wait() for i in (0, 1)
                    )), 5)
                    # When cancellation arrives repeatedly during the two physical drains.
                    if timed_out:
                        clock.elapsed = 61.0
                    else:
                        running.cancel()
                    await asyncio.wait_for(asyncio.gather(*(
                        service.parents[i].cancel_requested.wait() for i in (0, 1)
                    )), 5)
                    for _ in range(3):
                        running.cancel()
                        await asyncio.wait_for(turn(), 5)
                        self.assertFalse(running.done())
                        self.assertEqual(sorted(service.active), [0, 1])
                        self.assertEqual([parent.cancellations for parent in service.parents],
                                         [1, 1, 0])
                        self.assertEqual(reports.items, [])
                    service.parents[0].release.set()
                    await asyncio.wait_for(service.parents[0].finished.wait(), 5)
                    await asyncio.wait_for(turn(), 5)
                    self.assertFalse(running.done())
                    self.assertFalse(service.parents[2].entered.is_set())
                    service.parents[1].release.set()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(running, 5)
                # Then every admitted call drains before cancellation, without queued work/fallback.
                self.assertEqual(service.active, [])
                self.assertEqual(service.peak, 2)
                self.assertFalse(service.parents[2].entered.is_set())
                self.assertEqual(reports.items, [])
                self.assertEqual(asyncio.all_tasks(), before)
