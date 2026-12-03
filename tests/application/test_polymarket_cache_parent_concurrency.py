import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.models import TextContent
from tests.application.polymarket_concurrency_fixture import ConcurrentService, settle_concurrent
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    PARENTS,
    REPLIES,
    SHORT_BLOCKS,
    assert_expected_batch,
    observation,
)
from tests.application.polymarket_summary_llm_fixture import Reports, reply


class PolymarketCacheParentConcurrencyTests(IsolatedAsyncioTestCase):
    async def test_reuses_current_ranked_data_when_warm_hit_and_cold_misses_overlap(self) -> None:
        # Given one warm middle parent and two cold parents sharing the same service cache.
        service, reports = ConcurrentService(), Reports()
        cache = PolymarketShorteningCache(service)
        service.parents[1].release.set()
        await shorten_observation(
            observation((PARENTS[1],)), service, system_prompt="policy", node="summary",
            timeout_seconds=60, source_id="warm-feed", reporter=reports, cache=cache,
            max_concurrency=2,
        )
        prepared = observation()
        original = prepared.original_batch.model_dump_json()
        # When a hit frees capacity for both cold calls, which finish in reverse rank order.
        running = asyncio.create_task(shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=60,
            source_id="feed", reporter=reports, cache=cache, max_concurrency=2,
        ))
        self.addAsyncCleanup(settle_concurrent, service, running)
        await asyncio.wait_for(asyncio.gather(*(
            service.parents[index].entered.wait() for index in (0, 2)
        )), 5)
        self.assertEqual(sorted(service.active), [0, 2])
        self.assertEqual(service.peak, 2)
        service.parents[2].release.set()
        await asyncio.wait_for(service.parents[2].finished.wait(), 5)
        self.assertFalse(running.done())
        service.parents[0].release.set()
        result = await asyncio.wait_for(running, 5)
        current_parent = replace(
            PARENTS[0], ordinal=2, url="https://polymarket.com/event/current",
            detail_lines=("Vol: 987.65K; Mkts: 2/12",),
            children=(
                replace(PARENTS[0].children[0], probability_text="12.34%",
                        outcome_label="Maybe", show_outcome_label=True),
                replace(PARENTS[0].children[1], probability_text="87.66%",
                        show_outcome_label=False),
            ),
        )
        current = observation((
            replace(PARENTS[2], ordinal=1), current_parent, replace(PARENTS[1], ordinal=3),
        ))
        current_event = current.original_batch.events[0].model_copy(update={
            "external_id": "current-identity", "attributes": {"current": True},
            "occurred_at": datetime(2026, 12, 2, tzinfo=UTC),
        })
        current = replace(current, original_batch=current.original_batch.model_copy(update={
            "events": (current_event,), "checkpoint": {"revision": 10},
        }))
        reused = await shorten_observation(
            current, service, system_prompt="policy", node="summary", timeout_seconds=60,
            source_id="another-feed", reporter=reports, cache=cache, max_concurrency=2,
        )
        # Then every accepted title is reusable at its new rank with this observation's data.
        assert_expected_batch(result, "\n\n".join((HEADER, *SHORT_BLOCKS)))
        self.assertEqual(prepared.original_batch.model_dump_json(), original)
        content = reused.events[0].content
        assert isinstance(content, TextContent)
        self.assertEqual(content.text, "\n\n".join((
            HEADER, SHORT_BLOCKS[2].replace("03", "01", 1),
            "02 \u00b7 2027 French election winner (https://polymarket.com/event/current)\n"
            "Vol: 987.65K; Mkts: 2/12\n- Camille Dupont \u2014 Maybe 12.34%\n"
            "- Alex Martin \u2014 87.66%", SHORT_BLOCKS[1].replace("02", "03", 1),
        )))
        assert content.presentation is not None
        self.assertEqual(content.presentation.render_text(), content.text)
        self.assertEqual([(span.text, span.bold, span.url)
                          for span in content.presentation.spans if span.url], [
            ("2027 French election winner", True, "https://polymarket.com/event/current"),
        ])
        self.assertEqual(reused, current.original_batch.model_copy(update={
            "events": (current_event.model_copy(update={"content": content}),),
        }))
        self.assertEqual([service.admissions.get_nowait()
                          for _ in range(service.admissions.qsize())], [1, 0, 2])
        self.assertEqual((service.active, service.peak, reports.items), ([], 2, []))

    async def test_retries_only_rejected_miss_when_concurrent_siblings_are_reusable(self) -> None:
        # Given a first reply whose escaping exceeds the final mandatory base's exact cap.
        prepared = observation()
        plan = prepared.render_plan
        assert plan is not None
        base = replace(plan, parents=tuple(
            replace(parent, title=title, children=(), detail_lines=())
            for parent, title in zip(plan.parents, (
                PARENTS[0].title, "2032 host city", "2028 championship winner",
            ), strict=True)
        ))
        cap = len(prepared.original_batch.events[0].model_copy(update={
            "content": base.render_content(),
        }).model_dump_json().encode("utf-8"))
        limited = replace(prepared, render_plan=replace(plan, max_event_bytes=cap))
        rejected = json.dumps({
            "title": '"' * len(PARENTS[0].title),
            "markets": [{"id": child.ordinal, "label": child.label}
                        for child in PARENTS[0].children],
        })
        service = ConcurrentService((reply(rejected), reply(REPLIES[1]), reply(REPLIES[2])))
        cache, reports = PolymarketShorteningCache(service), Reports()
        running = asyncio.create_task(shorten_observation(
            limited, service, system_prompt="policy", node="summary", timeout_seconds=60,
            source_id="feed", reporter=reports, cache=cache, max_concurrency=2,
        ))
        self.addAsyncCleanup(settle_concurrent, service, running)
        await asyncio.wait_for(asyncio.gather(*(
            service.parents[index].entered.wait() for index in (0, 1)
        )), 5)
        # When later savings finish first, then the rejected input is tried with a valid reply.
        for index in (1, 2, 0):
            await asyncio.wait_for(service.parents[index].entered.wait(), 5)
            service.parents[index].release.set()
            await asyncio.wait_for(service.parents[index].finished.wait(), 5)
        result = await asyncio.wait_for(running, 5)
        service.outcomes = tuple(reply(text) for text in REPLIES)
        retried = await shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=60,
            source_id="another-feed", reporter=reports, cache=cache, max_concurrency=2,
        )
        # Then rejection is never published, while both accepted siblings avoid another call.
        assert_expected_batch(result, "\n\n".join((
            HEADER, "01 · " + PARENTS[0].title, "02 · 2032 host city",
            "03 · 2028 championship winner",
        )))
        assert_expected_batch(retried, "\n\n".join((HEADER, *SHORT_BLOCKS)))
        self.assertEqual([service.admissions.get_nowait()
                          for _ in range(service.admissions.qsize())], [0, 1, 2, 0])
        report, = reports.items
        assert report.detail is not None
        self.assertEqual((report.detail.parent_slot, report.detail.failure_code),
                         (1, "render_limit"))
        self.assertEqual((service.active, service.peak), ([], 2))
