from dataclasses import replace
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import MAX_EVENT_BYTES, TextContent, TextPresentation, TextSpan
from relay_engine.domain.polymarket import (
    PolymarketCheckpoint,
    PolymarketSettings,
    prepare_observation,
)
from relay_engine.domain.polymarket_shortening import build_shortening_prompt
from relay_engine.domain.polymarket_summary import prepare_page
from tests.application.polymarket_per_event_fixture import (
    PARENTS,
    REPLIES,
    REQUESTS,
    RecordingService,
    observation,
)
from tests.application.polymarket_summary_llm_fixture import Reports, reply
from tests.sources.polymarket_fixture import event
from tests.sources.polymarket_mixed_fixture import MIXED_NOW


class PolymarketShorteningCacheTests(IsolatedAsyncioTestCase):
    async def test_reuses_titles_with_fresh_fields_when_parent_rank_changes(self) -> None:
        # Given validated titles from the same service, with all later non-title data changed.
        service = RecordingService(tuple(reply(text) for text in (
            *REPLIES, REPLIES[1], REPLIES[0], REPLIES[2],
        )))
        cache, reports = PolymarketShorteningCache(service), Reports()
        await shorten_observation(
            observation(), service, system_prompt="policy", node="summary",
            timeout_seconds=1, source_id="feed", reporter=reports, cache=cache,
        )
        parent = replace(
            PARENTS[0], ordinal=2, kind=None, url="https://polymarket.com/event/current",
            detail_lines=("Vol: 987.65K; Mkts: 2/12", "Settlement: updated rules"),
            children=(
                replace(PARENTS[0].children[0], probability_text="12.34%",
                        outcome_label="Maybe", show_outcome_label=True),
                replace(PARENTS[0].children[1], probability_text="87.66%",
                        outcome_label="Yes", show_outcome_label=False),
            ),
        )
        prepared = observation((replace(PARENTS[1], ordinal=1), parent, PARENTS[2]))
        current = prepared.original_batch
        event = current.events[0].model_copy(update={
            "external_id": "current-identity", "attributes": {"current": True},
            "occurred_at": datetime(2026, 12, 2, tzinfo=UTC),
        })
        prepared = replace(prepared, original_batch=current.model_copy(update={
            "events": (event,), "checkpoint": {"revision": 10},
        }))
        # When the same exact title inputs recur at different ranks and with fresh quotes.
        result = await shorten_observation(
            prepared, service, system_prompt="policy", node="summary",
            timeout_seconds=1, source_id="another-feed", reporter=reports, cache=cache,
        )
        # Then no additional provider work occurs and only titles come from the cache.
        self.assertEqual(len(service.calls), 3)
        content = result.events[0].content
        assert isinstance(content, TextContent)
        self.assertEqual(content.text, (
            "Polymarket \u00b7 TOP 10\n\n01 \u00b7 2032 host city\n\n"
            "02 \u00b7 2027 French election winner (https://polymarket.com/event/current)\n"
            "Vol: 987.65K; Mkts: 2/12\n"
            "Settlement: updated rules\n- Camille Dupont \u2014 Maybe 12.34%\n"
            "- Alex Martin \u2014 87.66%\n\n03 \u00b7 2028 championship winner\n"
            "Settlement: regulation time only\n- North City \u2014 75.00%\n"
            "- South Town \u2014 25.00%"
        ))
        assert content.presentation is not None
        self.assertEqual(content.presentation.render_text(), content.text)
        self.assertEqual([(span.text, span.bold, span.url)
                          for span in content.presentation.spans if span.url], [
            ("2027 French election winner", True, "https://polymarket.com/event/current"),
        ])
        self.assertEqual([span.text for span in content.presentation.spans
                          if span.bold and span.text.endswith("%")],
                         ["12.34%", "87.66%", "75.00%", "25.00%"])
        self.assertEqual(result.events[0].model_dump(exclude={"content"}),
                         event.model_dump(exclude={"content"}))
        self.assertEqual((result.has_checkpoint, result.checkpoint), (True, {"revision": 10}))
        self.assertEqual(reports.items, [])

    async def test_calls_service_when_exact_title_inputs_system_or_node_change(self) -> None:
        # Given one cached request and changes to every part of its exact key.
        parent = PARENTS[0]
        changed_parents = (
            replace(parent, title=parent.title + " "),
            replace(parent, children=(replace(parent.children[0], label="Another candidate"),
                                      parent.children[1])),
            replace(parent, children=(replace(parent.children[0], ordinal=8), parent.children[1])),
            replace(parent, children=tuple(reversed(parent.children))),
        )
        cases = (*((changed, "policy", "summary") for changed in changed_parents),
                 (parent, "policy ", "summary"), (parent, "policy", "other-node"))
        for changed, system, node in cases:
            with self.subTest(parent=changed, system=system, node=node):
                unchanged = build_shortening_prompt(changed, system_prompt=system)
                service = RecordingService((reply(REPLIES[0]), reply(unchanged)))
                cache = PolymarketShorteningCache(service)
                await shorten_observation(
                    observation((parent,)), service, system_prompt="policy", node="summary",
                    timeout_seconds=1, source_id="feed", reporter=Reports(), cache=cache,
                )
                prepared = observation((changed,))
                # When the changed input is shortened through the same cache.
                result = await shorten_observation(
                    prepared, service, system_prompt=system, node=node,
                    timeout_seconds=1, source_id="feed", reporter=Reports(), cache=cache,
                )
                # Then an independent unchanged response preserves this observation's identity.
                self.assertIs(result, prepared.original_batch)
                self.assertEqual(len(service.calls), 2)

    async def test_isolates_results_and_rejects_rebinding_when_service_changes(self) -> None:
        # Given equal requests sent through separate service lifetimes.
        first = RecordingService((reply(REPLIES[1]),))
        second = RecordingService((reply('{"title":"Host selection","markets":[]}'),))
        cache = PolymarketShorteningCache(first)
        prepared, reports = observation((PARENTS[1],)), Reports()
        await shorten_observation(
            prepared, first, system_prompt="policy", node="summary",
            timeout_seconds=1, source_id="feed", reporter=reports, cache=cache,
        )
        # When a cache is accidentally reused with another service, then explicitly isolated.
        with self.assertRaises(ValueConstraintError) as raised:
            await shorten_observation(
                prepared, second, system_prompt="policy", node="summary",
                timeout_seconds=1, source_id="feed", reporter=reports, cache=cache,
            )
        result = await shorten_observation(
            prepared, second, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=PolymarketShorteningCache(second),
        )
        # Then the mismatch is safe and explicit; the new service supplies its own titles.
        self.assertEqual(str(raised.exception),
                         "Polymarket shortening cache belongs to another service")
        self.assertEqual((len(first.calls), len(second.calls)), (1, 1))
        content = result.events[0].content
        assert isinstance(content, TextContent)
        self.assertEqual(content.text, "Polymarket \u00b7 TOP 10\n\n02 \u00b7 Host selection")
        self.assertEqual(reports.items, [])

    async def test_evicts_oldest_unpromoted_entry_when_capacity_exceeds_128(self) -> None:
        # Given 128 distinct validated parent results in one service-bound cache.
        parents = tuple(replace(PARENTS[1], title=f"Host city selection {index}")
                        for index in range(129))
        prepared = tuple(observation((parent,)) for parent in parents)
        service = RecordingService((reply(REPLIES[1]),) * 131)
        cache, reports = PolymarketShorteningCache(service), Reports()
        for item in prepared[:128]:
            await shorten_observation(
                item, service, system_prompt="policy", node="summary", timeout_seconds=1,
                source_id="feed", reporter=reports, cache=cache,
            )
        # When a hit promotes entry 0 before entry 128 forces one eviction.
        results = []
        for index in (0, 128, 0, 2, 1):
            results.append(await shorten_observation(
                prepared[index], service, system_prompt="policy", node="summary",
                timeout_seconds=1, source_id="feed", reporter=reports, cache=cache,
            ))
        # Then only the new entry and evicted entry 1 require calls; 0 and 2 remain reusable.
        self.assertEqual(len(service.calls), 130)
        self.assertEqual([prompt for prompt, _, _ in service.calls[128:]], [
            build_shortening_prompt(parents[index], system_prompt="policy") for index in (128, 1)
        ])
        for result in results:
            content = result.events[0].content
            assert isinstance(content, TextContent)
            self.assertEqual(content.text, "Polymarket \u00b7 TOP 10\n\n02 \u00b7 2032 host city")
        self.assertEqual(reports.items, [])

    async def test_preserves_identity_and_optional_reuse_when_success_is_unchanged(self) -> None:
        # Given a complete unchanged response, with and without optional caching.
        for enabled in (False, True):
            with self.subTest(cache=enabled):
                prepared = observation((PARENTS[0],))
                service = RecordingService((reply(REQUESTS[0]),) * 2)
                cache = PolymarketShorteningCache(service) if enabled else None
                reports = Reports()
                # When the same observation is shortened twice.
                results = [await shorten_observation(
                    prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
                    source_id="feed", reporter=reports, cache=cache,
                ) for _ in range(2)]
                # Then unchanged successes preserve identity and only opted-in callers reuse them.
                self.assertTrue(all(result is prepared.original_batch for result in results))
                self.assertEqual(len(service.calls), 1 if enabled else 2)
                self.assertEqual(reports.items, [])

    async def test_reuses_cached_titles_when_top_n_changes_and_parent_moves_above_ten(self) -> None:
        # Given ten distinct titles cached from a real Top10 page with earlier links and details.
        warm_page = prepare_page([
            event(str(i), f"Row {i}") | {"slug": f"old-{i}"} for i in range(1, 11)
        ], now=MIXED_NOW, top_n=10)
        warm = prepare_observation(warm_page, None, MAX_EVENT_BYTES, top_n=10)
        service = RecordingService(tuple(
            reply(f'{{"title":"P{i}","markets":[]}}') for i in range(1, 101)
        ))
        cache, reports = PolymarketShorteningCache(service), Reports()
        await shorten_observation(
            warm, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        self.assertEqual(len(service.calls), 10)
        order = (*range(11, 101), *range(10, 0, -1))
        page = prepare_page([
            event(str(i), f"Row {i}") | {"slug": str(i), "volume24hr": None} for i in order
        ], now=MIXED_NOW, top_n=100)
        prepared = prepare_observation(
            page, PolymarketCheckpoint.model_validate(warm.original_batch.checkpoint),
            MAX_EVENT_BYTES, top_n=100,
            max_text_bytes=PolymarketSettings(top_n=100).total_text_budget,
        )
        current = prepared.original_batch.events[0].model_copy(update={
            "occurred_at": MIXED_NOW, "attributes": {"current": True},
        })
        prepared = replace(prepared, original_batch=prepared.original_batch.model_copy(update={
            "events": (current,),
        }))
        original = prepared.original_batch.model_dump_json()
        # When Top100 moves the cached parents to ranks 91-100, with original rank 1 at 100.
        result = await shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        # Then only 90 new inputs need calls; every current row, link and rich span survives.
        self.assertEqual(len(service.calls), 100)
        self.assertEqual(service.calls.count(('{"title":"Row 1","markets":[]}',
                                             "policy", "summary")), 1)
        self.assertEqual(service.calls, [
            (f'{{"title":"Row {i}","markets":[]}}', "policy", "summary") for i in range(1, 101)
        ])
        only_event, = result.events
        content = only_event.content
        self.assertEqual(content, TextContent(
            text="\n\n".join((
                "Polymarket \u00b7 TOP 100",
                *(f"{rank:02d} \u00b7 P{i} (https://polymarket.com/event/{i})\nMkts\uff1a0/0"
                  for rank, i in enumerate(order, 1)),
            )),
            presentation=TextPresentation(spans=(
                TextSpan(text="Polymarket \u00b7 TOP 100", bold=True),
                *(span for rank, i in enumerate(order, 1) for span in (
                    TextSpan(text=f"\n\n{rank:02d} \u00b7 "),
                    TextSpan(text=f"P{i}", bold=True, url=f"https://polymarket.com/event/{i}"),
                    TextSpan(text="\nMkts\uff1a0/0"),
                )),
            )),
        ))
        self.assertEqual(result, prepared.original_batch.model_copy(update={
            "events": (current.model_copy(update={"content": content}),),
        }))
        self.assertEqual(prepared.original_batch.model_dump_json(), original)
        for batch, top_n in (
            (warm.original_batch, 10), (prepared.original_batch, 100), (result, 100),
        ):
            only_event, = batch.events
            assert isinstance(only_event.content, TextContent)
            self.assertLessEqual(len(only_event.content.text.encode("utf-8")), 500 * top_n)
            self.assertLessEqual(len(only_event.model_dump_json().encode("utf-8")), MAX_EVENT_BYTES)
        self.assertEqual((warm_page.parse_fallbacks, page.parse_fallbacks), ((), ()))
        self.assertEqual(reports.items, [])
