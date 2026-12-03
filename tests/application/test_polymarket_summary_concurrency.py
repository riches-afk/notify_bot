import asyncio
import json
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.llm import LlmError, LlmReply
from tests.application.polymarket_concurrency_fixture import ConcurrentService, settle_concurrent
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    ORIGINAL_FIRST,
    ORIGINAL_SECOND,
    REPLIES,
    SHORT_BLOCKS,
    assert_expected_batch,
    observation,
)
from tests.application.polymarket_summary_llm_fixture import Reports, reply
from tests.application.source_runner_fixture import turn


class PolymarketSummaryConcurrencyTests(IsolatedAsyncioTestCase):
    async def test_bounds_overlap_and_preserves_rank_when_parent_completions_are_reordered(
        self,
    ) -> None:
        # Given three independent parents and omitted, serial, bounded or excess capacity.
        for cap, completion_order in (
            (None, (0, 1, 2)), (1, (0, 1, 2)), (2, (1, 2, 0)), (5, (2, 1, 0)),
        ):
            with self.subTest(max_concurrency=cap):
                prepared, service, reports = observation(), ConcurrentService(), Reports()
                original = prepared.original_batch.model_dump_json()
                limit = min(cap if cap is not None else 1, 3)
                # When admitted calls remain blocked until individually released.
                if cap is None:
                    running = asyncio.create_task(shorten_observation(
                        prepared, service, system_prompt="test instruction", node="summary",
                        timeout_seconds=60, source_id="feed", reporter=reports,
                    ))
                else:
                    running = asyncio.create_task(shorten_observation(
                        prepared, service, system_prompt="test instruction", node="summary",
                        timeout_seconds=60, source_id="feed", reporter=reports,
                        max_concurrency=cap,
                    ))
                self.addAsyncCleanup(settle_concurrent, service, running)
                await asyncio.wait_for(asyncio.gather(*(
                    service.parents[i].entered.wait() for i in range(limit)
                )), 5)
                await asyncio.wait_for(turn(), 5)
                # Then exactly the local capacity overlaps, with no early aggregate result.
                self.assertEqual(sorted(service.active), list(range(limit)))
                self.assertEqual(service.peak, limit)
                self.assertFalse(running.done())
                for index in completion_order:
                    parent = service.parents[index]
                    await asyncio.wait_for(parent.entered.wait(), 5)
                    parent.release.set()
                    await asyncio.wait_for(parent.finished.wait(), 5)
                result = await asyncio.wait_for(running, 5)
                assert_expected_batch(result, "\n\n".join((HEADER, *SHORT_BLOCKS)))
                self.assertEqual(prepared.original_batch.model_dump_json(), original)
                self.assertEqual(service.peak, limit)
                self.assertEqual(reports.items, [])

    async def test_gives_each_observation_its_own_cap_when_the_service_is_shared(self) -> None:
        # Given two observations sharing an uncapped service, each with two local slots.
        service = ConcurrentService()
        reports = (Reports(), Reports())
        # When both observations run while every provider completion is blocked.
        running = tuple(asyncio.create_task(shorten_observation(
            observation(), service, system_prompt="test instruction", node="summary",
            timeout_seconds=60, source_id="feed", reporter=reporter, max_concurrency=2,
        )) for reporter in reports)
        for task in running:
            self.addAsyncCleanup(settle_concurrent, service, task)
        admitted = await asyncio.wait_for(asyncio.gather(*(
            service.admissions.get() for _ in range(4)
        )), 5)
        await asyncio.wait_for(turn(), 5)
        # Then four physical calls coexist without sharing an observation-level semaphore.
        self.assertEqual(sorted(admitted), [0, 0, 1, 1])
        self.assertEqual(sorted(service.active), [0, 0, 1, 1])
        for parent in service.parents:
            parent.release.set()
        results = await asyncio.wait_for(asyncio.gather(*running), 5)
        for result in results:
            assert_expected_batch(result, "\n\n".join((HEADER, *SHORT_BLOCKS)))
        self.assertEqual(service.peak, 4)
        self.assertEqual([reporter.items for reporter in reports], [[], []])

    async def test_preserves_sibling_results_when_a_concurrent_parent_needs_fallback(self) -> None:
        # Given an expected call or reply failure while another parent remains in flight.
        failures: tuple[tuple[LlmError | LlmReply, str], ...] = (
            (LlmError("provider_error", status_code=503), "llm_error"),
            (reply("{invalid-json"), "invalid_json"),
        )
        for failure, code in failures:
            with self.subTest(failure_code=code):
                service = ConcurrentService((reply(REPLIES[0]), failure, reply(REPLIES[2])))
                reports = Reports()
                running = asyncio.create_task(shorten_observation(
                    observation(), service, system_prompt="test instruction", node="summary",
                    timeout_seconds=60, source_id="feed", reporter=reports, max_concurrency=2,
                ))
                self.addAsyncCleanup(settle_concurrent, service, running)
                await asyncio.wait_for(asyncio.gather(*(
                    service.parents[i].entered.wait() for i in (0, 1)
                )), 5)
                # When the failed parent frees a slot before the first ranked parent finishes.
                service.parents[1].release.set()
                await asyncio.wait_for(service.parents[2].entered.wait(), 5)
                self.assertEqual(sorted(service.active), [0, 2])
                service.parents[2].release.set()
                await asyncio.wait_for(service.parents[2].finished.wait(), 5)
                self.assertFalse(running.done())
                service.parents[0].release.set()
                result = await asyncio.wait_for(running, 5)
                # Then only the failed parent keeps its original text and failure location.
                assert_expected_batch(result, "\n\n".join((
                    HEADER, SHORT_BLOCKS[0], ORIGINAL_SECOND, SHORT_BLOCKS[2],
                )))
                report, = reports.items
                detail = report.detail
                assert detail is not None
                self.assertEqual((detail.parent_slot, detail.parent_count, detail.child_count,
                                  detail.failure_code), (2, 1, 0, code))
                self.assertEqual(service.peak, 2)

    async def test_accepts_earlier_json_growth_when_later_savings_complete_first(self) -> None:
        # Given an exact original event cap and a first title whose JSON escaping grows it.
        prepared = observation()
        plan = prepared.render_plan
        assert plan is not None
        cap = len(prepared.original_batch.events[0].model_dump_json().encode("utf-8"))
        prepared = replace(prepared, render_plan=replace(plan, max_event_bytes=cap))
        first = json.dumps({
            "title": '"' * len(plan.parents[0].title),
            "markets": [{"id": child.ordinal, "label": child.label}
                        for child in plan.parents[0].children],
        })
        service = ConcurrentService((reply(first), reply(REPLIES[1]), reply(REPLIES[2])))
        reports = Reports()
        running = asyncio.create_task(shorten_observation(
            prepared, service, system_prompt="test instruction", node="summary",
            timeout_seconds=60, source_id="feed", reporter=reports, max_concurrency=3,
        ))
        self.addAsyncCleanup(settle_concurrent, service, running)
        await asyncio.wait_for(asyncio.gather(*(
            parent.entered.wait() for parent in service.parents
        )), 5)
        # When the two later parents finish before the first ranked candidate is available.
        for index in (2, 1, 0):
            service.parents[index].release.set()
            await asyncio.wait_for(service.parents[index].finished.wait(), 5)
        result = await asyncio.wait_for(running, 5)
        # Then all resolved savings fund the first replacement regardless of completion order.
        assert_expected_batch(result, "\n\n".join((
            HEADER, ORIGINAL_FIRST.replace(plan.parents[0].title, '"' * len(plan.parents[0].title)),
            SHORT_BLOCKS[1], SHORT_BLOCKS[2],
        )))
        self.assertLessEqual(len(result.events[0].model_dump_json().encode("utf-8")), cap)
        self.assertEqual(reports.items, [])
