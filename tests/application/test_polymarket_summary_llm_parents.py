import asyncio
import json
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.llm import LlmError, LlmReply
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    ORIGINAL_FIRST,
    ORIGINAL_SECOND,
    REPLIES,
    REQUESTS,
    SHORT_BLOCKS,
    GatedRecordingService,
    RecordingService,
    expected_batch,
    observation,
    settle_gated,
)
from tests.application.polymarket_summary_llm_fixture import Reports, reply
from tests.application.source_runner_fixture import turn


class PolymarketParentLifecycleTests(IsolatedAsyncioTestCase):
    async def test_waits_for_physical_drain_when_middle_parent_times_out(self) -> None:
        # Given one successful parent, a blocked middle completion and a later success.
        service = GatedRecordingService(tuple(reply(text) for text in REPLIES))
        reports = Reports()
        running = asyncio.create_task(shorten_observation(
            observation(), service, system_prompt="test instruction", node="summary",
            timeout_seconds=0.01, source_id="feed", reporter=reports,
        ))
        self.addAsyncCleanup(settle_gated, service, running)
        # When the middle deadline expires but its provider has not physically finished.
        try:
            await asyncio.wait_for(service.cancel_requested.wait(), 5)
            self.assertEqual(len(service.calls), 2)
            self.assertFalse(service.finished.is_set())
            self.assertFalse(running.done())
            self.assertEqual(reports.items, [])
        finally:
            service.release.set()
        result = await asyncio.wait_for(running, 5)
        # Then the next call runs after drain with a fresh budget and both successes survive.
        self.assertTrue(service.finished.is_set())
        self.assertEqual(len(service.calls), 3)
        self.assertEqual(result, expected_batch("\n".join((
            HEADER, SHORT_BLOCKS[0], ORIGINAL_SECOND, SHORT_BLOCKS[2],
        ))))
        report, = reports.items
        assert report.detail is not None
        self.assertEqual((report.detail.failure_code, report.detail.parent_slot,
                          report.detail.parent_count, report.detail.child_count),
                         ("call_timeout", 2, 1, 0))

    async def test_stops_before_later_parent_when_external_cancellation_is_repeated(self) -> None:
        # Given external cancellation during an active call or owned-timeout cleanup.
        for timeout in (10, 0.01):
            with self.subTest(timeout=timeout):
                service = GatedRecordingService(tuple(reply(text) for text in REPLIES))
                reports = Reports()
                running = asyncio.create_task(shorten_observation(
                    observation(), service, system_prompt="test instruction", node="summary",
                    timeout_seconds=timeout, source_id="feed", reporter=reports,
                ))
                self.addAsyncCleanup(settle_gated, service, running)
                try:
                    await asyncio.wait_for(service.entered.wait(), 5)
                    if timeout == 10:
                        running.cancel()
                    await asyncio.wait_for(service.cancel_requested.wait(), 5)
                    # When the caller repeatedly cancels while provider cleanup is still blocked.
                    for _ in range(3):
                        running.cancel()
                        await turn()
                        self.assertFalse(running.done())
                        self.assertFalse(service.finished.is_set())
                        self.assertEqual(len(service.calls), 2)
                finally:
                    service.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
                # Then cancellation propagates after drain without another parent or fallback.
                self.assertTrue(service.finished.is_set())
                self.assertEqual(len(service.calls), 2)
                self.assertEqual(reports.items, [])

    async def test_rolls_back_only_current_parent_when_json_escaping_exceeds_event_cap(
        self,
    ) -> None:
        # Given an admitted original and equal-length quotes that grow only its JSON encoding.
        prepared = observation()
        plan = prepared.render_plan
        assert plan is not None
        cap = len(prepared.original_batch.events[0].model_dump_json().encode("utf-8"))
        prepared = replace(prepared, render_plan=replace(plan, max_event_bytes=cap))
        first = REQUESTS[0].replace(
            "Who will win the 2027 French presidential election?", "2027 French election winner",
        )
        middle = json.dumps({"title": '"' * len(plan.parents[1].title), "markets": []})
        service = RecordingService((reply(first), reply(middle), reply(REPLIES[2])))
        reports = Reports()
        # When each candidate is rendered with prior accepted patches and original later parents.
        result = await shorten_observation(
            prepared, service, system_prompt="test instruction", node="summary",
            timeout_seconds=1, source_id="feed", reporter=reports,
        )
        # Then only the oversized middle patch rolls back, and the next valid patch still applies.
        first_block = ORIGINAL_FIRST.replace(
            "Who will win the 2027 French presidential election?", "2027 French election winner",
        )
        self.assertEqual(result, expected_batch("\n".join((
            HEADER, first_block, ORIGINAL_SECOND, SHORT_BLOCKS[2],
        ))))
        report, = reports.items
        assert report.detail is not None
        self.assertEqual((report.detail.failure_code, report.detail.parent_slot,
                          report.detail.parent_count, report.detail.child_count),
                         ("render_limit", 2, 1, 0))

    async def test_preserves_original_object_when_every_parent_is_unchanged_or_fails(self) -> None:
        # Given complete unchanged replies or independent expected failures for every parent.
        cases: tuple[tuple[tuple[LlmReply | LlmError, ...], list[int]], ...] = (
            (tuple(reply(text) for text in REQUESTS), []),
            ((LlmError("provider_error"),) * 3, [1, 2, 3]),
        )
        for outcomes, failed_slots in cases:
            with self.subTest(failed_slots=failed_slots):
                prepared = observation()
                service = RecordingService(outcomes)
                reports = Reports()
                # When none of the independent calls yields an actual title change.
                result = await shorten_observation(
                    prepared, service, system_prompt="test instruction", node="summary",
                    timeout_seconds=1, source_id="feed", reporter=reports,
                )
                # Then batch object identity survives and reports refer only to failed parents.
                self.assertIs(result, prepared.original_batch)
                self.assertEqual(len(service.calls), 3)
                self.assertEqual([report.detail.parent_slot for report in reports.items
                                  if report.detail is not None], failed_slots)
