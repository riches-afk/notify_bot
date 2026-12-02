import json
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.llm import LlmError
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    ORIGINAL_FIRST,
    ORIGINAL_SECOND,
    PARENTS,
    REPLIES,
    REQUESTS,
    SHORT_BLOCKS,
    RecordingService,
    assert_expected_batch,
    observation,
)
from tests.application.polymarket_summary_llm_fixture import Reports, Service, reply


class PolymarketShorteningCacheFailureTests(IsolatedAsyncioTestCase):
    async def test_retries_then_reuses_success_when_previous_reply_or_call_failed(self) -> None:
        # Given expected call, completeness, parse, correspondence and label failures.
        cases = (
            (LlmError("provider_error"), "llm_error"),
            (reply(REPLIES[0], complete=False), "incomplete_reply"),
            (reply(REPLIES[0], finish_reason="length"), "incomplete_reply"),
            (reply("{invalid"), "invalid_json"),
            (reply('{"title":"Winner","markets":[]}'), "item_mismatch"),
            (reply(REPLIES[0].replace("Camille Dupont", "Bad\\nLabel")), "invalid_label"),
        )
        for failure, code in cases:
            with self.subTest(code=code, failure=failure):
                prepared = observation((PARENTS[0],))
                service = RecordingService((failure, reply(REPLIES[0]), reply(REQUESTS[0])))
                cache, reports = PolymarketShorteningCache(service), Reports()
                # When a failed attempt is followed by a valid result and the same input again.
                results = [await shorten_observation(
                    prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
                    source_id="feed", reporter=reports, cache=cache,
                ) for _ in range(3)]
                # Then only the validated success is reusable; fallback never suppresses a retry.
                self.assertIs(results[0], prepared.original_batch)
                assert_expected_batch(results[1], HEADER + "\n\n" + SHORT_BLOCKS[0])
                self.assertEqual(results[2], results[1])
                self.assertEqual(len(service.calls), 2)
                self.assertEqual([item.detail.failure_code for item in reports.items
                                  if item.detail is not None], [code])

    async def test_retries_when_prior_valid_reply_exceeded_aggregate_render_budget(self) -> None:
        # Given equal-length quote text that exceeds only the serialized event cap.
        prepared = observation((PARENTS[1],))
        plan = prepared.render_plan
        assert plan is not None
        cap = len(prepared.original_batch.events[0].model_dump_json().encode("utf-8"))
        limited = replace(prepared, render_plan=replace(plan, max_event_bytes=cap))
        quotes = json.dumps({"title": '"' * len(PARENTS[1].title), "markets": []})
        service = RecordingService((reply(quotes), reply(REPLIES[1]), reply(REQUESTS[1])))
        cache, reports = PolymarketShorteningCache(service), Reports()
        # When rendering first rejects the reply, then a later attempt succeeds and recurs.
        results = []
        for item in (limited, prepared, prepared):
            results.append(await shorten_observation(
                item, service, system_prompt="policy", node="summary", timeout_seconds=1,
                source_id="feed", reporter=reports, cache=cache,
            ))
        # Then no rejected replacement was published before aggregate rendering succeeded.
        self.assertIs(results[0], prepared.original_batch)
        assert_expected_batch(results[1], HEADER + "\n\n" + SHORT_BLOCKS[1])
        self.assertEqual(results[2], results[1])
        self.assertEqual(len(service.calls), 2)
        report, = reports.items
        assert report.detail is not None
        self.assertEqual(report.detail.failure_code, "render_limit")

    async def test_falls_back_only_current_hit_when_current_aggregate_budget_rejects_it(
        self,
    ) -> None:
        # Given cached valid results, including a title that grows JSON escaping.
        first_title = PARENTS[0].title[:-1]
        first_reply = REQUESTS[0].replace(PARENTS[0].title, first_title)
        quotes = json.dumps({"title": '"' * len(PARENTS[1].title), "markets": []})
        service = RecordingService((reply(first_reply), reply(quotes), reply(REPLIES[2])))
        cache, reports = PolymarketShorteningCache(service), Reports()
        prepared = observation()
        await shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        plan = prepared.render_plan
        assert plan is not None
        cap = len(prepared.original_batch.events[0].model_dump_json().encode("utf-8"))
        limited = replace(prepared, render_plan=replace(plan, max_event_bytes=cap))
        # When each hit is rendered with this observation's budget and accumulated replacements.
        result = await shorten_observation(
            limited, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        # Then successful sibling hits survive while the oversized middle hit falls back.
        assert_expected_batch(result, "\n\n".join((
            HEADER, ORIGINAL_FIRST.replace(PARENTS[0].title, first_title),
            ORIGINAL_SECOND, SHORT_BLOCKS[2],
        )))
        self.assertEqual(len(service.calls), 3)
        report, = reports.items
        assert report.detail is not None
        self.assertEqual((report.detail.failure_code, report.detail.parent_slot),
                         ("render_limit", 2))

    async def test_propagates_fault_and_retries_when_service_raises_unexpectedly(self) -> None:
        # Given an unexpected provider fault in a cache-enabled observation.
        for fault in (RuntimeError("private defect"), TimeoutError("foreign timeout")):
            with self.subTest(fault=type(fault)):
                prepared, service, reports = observation((PARENTS[0],)), Service(), Reports()
                service.error = fault
                cache = PolymarketShorteningCache(service)
                # When the fault propagates and the service is subsequently repaired.
                with self.assertRaises(type(fault)) as raised:
                    await shorten_observation(
                        prepared, service, system_prompt="policy", node="summary",
                        timeout_seconds=1,
                        source_id="feed", reporter=reports, cache=cache,
                    )
                service.error, service.result = None, reply(REPLIES[0])
                result = await shorten_observation(
                    prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
                    source_id="feed", reporter=reports, cache=cache,
                )
                # Then the original fault identity survives and does not occupy a cache entry.
                self.assertIs(raised.exception, fault)
                self.assertEqual(len(service.calls), 2)
                assert_expected_batch(result, HEADER + "\n\n" + SHORT_BLOCKS[0])
                self.assertEqual(reports.items, [])
