import json
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.llm import LlmError
from relay_engine.domain.models import MAX_EVENT_BYTES, JsonValue
from relay_engine.domain.polymarket import prepare_observation
from relay_engine.domain.polymarket_summary import prepare_page
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    ORIGINAL_FIRST,
    PARENTS,
    REPLIES,
    REQUESTS,
    SHORT_BLOCKS,
    RecordingService,
    assert_expected_batch,
    observation,
)
from tests.application.polymarket_summary_llm_fixture import Reports, Service, reply
from tests.sources.polymarket_mixed_fixture import MIXED_NOW
from tests.sources.polymarket_summary_fixture import binary_parent, digest_text, quoted_market


class PolymarketShorteningCacheFailureTests(IsolatedAsyncioTestCase):
    async def test_allocates_original_parent_when_sibling_succeeds_after_parent_failure(
        self,
    ) -> None:
        # Given omitted original blocks and a sibling whose valid shortening frees shared space.
        original_title, question = "Failed " + "x" * 2000, "q" * 900
        document: list[JsonValue] = [
            {**binary_parent(), "id": "failed", "title": original_title,
             "markets": [quoted_market(question=question)]},
            {**binary_parent(), "id": "success", "title": "Success " + "x" * 2200,
             "markets": [quoted_market(question=question)]},
        ]
        prepared = prepare_observation(prepare_page(document, now=MIXED_NOW), None, MAX_EVENT_BYTES)
        compact = reply(json.dumps({"title": "Short", "markets": [{"id": 1, "label": "Signal"}]}))
        for failure in (LlmError("provider_error"), reply("{invalid")):
            with self.subTest(failure=failure):
                service, reports = RecordingService((failure, compact)), Reports()
                # When one parent retains originals and the successful sibling is shortened.
                result = await shorten_observation(
                    prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
                    source_id="feed", reporter=reports, cache=PolymarketShorteningCache(service),
                )
                # Then final allocation admits the failed parent's entire original block as well.
                self.assertEqual(digest_text(result), (
                    f"Polymarket \u00b7 TOP 10\n\n01 \u00b7 {original_title} "
                    "(https://polymarket.com/event/signal-arrival)\n"
                    "Vol\uff1a120.5 \u00b7 Mkts\uff1a1/1\n"
                    f"- {question} \u2014 25.50%\n\n02 \u00b7 Short "
                    "(https://polymarket.com/event/signal-arrival)\n"
                    "Vol\uff1a120.5 \u00b7 Mkts\uff1a1/1\n"
                    "- Signal \u2014 25.50%"
                ))
                self.assertEqual([item.detail.parent_slot for item in reports.items
                                  if item.detail is not None], [1])

    async def test_reallocates_cached_labels_when_current_fields_and_pool_change(self) -> None:
        # Given two validated cached inputs whose original blocks competed for the old pool.
        originals: list[dict[str, JsonValue]] = [
            {**binary_parent(), "id": key, "title": label + "x" * 2000,
             "markets": [quoted_market(question="q" * 600)]}
            for key, label in (("a", "Alpha "), ("b", "Beta "))
        ]
        document: list[JsonValue] = [*originals]
        warm = prepare_observation(prepare_page(document, now=MIXED_NOW), None, MAX_EVENT_BYTES)
        alpha, beta = (reply(json.dumps({"title": label, "markets": [
            {"id": 1, "label": "Signal"},
        ]})) for label in ("Alpha", "Beta"))
        service = RecordingService((alpha, beta, beta, alpha, beta, alpha))
        cache, reports = PolymarketShorteningCache(service), Reports()
        await shorten_observation(
            warm, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        fresh: list[JsonValue] = [
            {**parent, "slug": f"fresh-{parent['id']}", "volume24hr": 2000, "markets": [
                quoted_market(question="q" * 600, prices=("1", "0")),
                {**quoted_market("inactive"), "active": False},
            ]} for parent in reversed(originals)
        ]
        prepared = prepare_observation(prepare_page(fresh, now=MIXED_NOW), None, MAX_EVENT_BYTES)
        plan = prepared.render_plan
        assert plan is not None
        details = "\nVol\uff1a2K \u00b7 Mkts\uff1a1/2\n- Signal \u2014 100.00%"
        tight = ("Polymarket \u00b7 TOP 10\n\n01 \u00b7 Beta "
                 "(https://polymarket.com/event/fresh-b)" + details
                 + "\n\n02 \u00b7 Alpha (https://polymarket.com/event/fresh-a)")
        for expected in (tight, tight + details):
            with self.subTest(budget=len(expected.encode("utf-8"))):
                current = replace(prepared, render_plan=replace(
                    plan, max_text_bytes=len(expected.encode("utf-8")),
                ))
                # When hits are allocated against current ranks, fields and exact-fit pools.
                result = await shorten_observation(
                    current, service, system_prompt="policy", node="summary", timeout_seconds=1,
                    source_id="feed", reporter=reports, cache=cache,
                )
                # Then complete current blocks are re-admitted without another provider request.
                self.assertEqual(digest_text(result), expected)
                self.assertEqual(len(service.calls), 2)
                self.assertEqual(reports.items, [])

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

    async def test_accepts_growing_cached_title_when_all_current_replacements_fit(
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
        # When all cached replacements are allocated together under the current budget.
        result = await shorten_observation(
            limited, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        # Then sibling savings fund the growing title without a stale intermediate rejection.
        assert_expected_batch(result, "\n\n".join((
            HEADER, ORIGINAL_FIRST.replace(PARENTS[0].title, first_title),
            "02 · " + '"' * len(PARENTS[1].title), SHORT_BLOCKS[2],
        )))
        self.assertEqual(len(service.calls), 3)
        self.assertLessEqual(len(result.events[0].model_dump_json().encode("utf-8")), cap)
        self.assertEqual(reports.items, [])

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
