from hashlib import sha256
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.application.polymarket_factory import PolymarketTop10Factory
from relay_engine.domain.models import (
    MAX_EVENT_BYTES,
    SourceEvent,
    TextContent,
    TextPresentation,
    TextSpan,
)
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    binary_parent,
    digest_text,
    quoted_market,
)


def offline_source(
    settings: PolymarketSettings, parents: list[WireObject],
) -> PolymarketTop10Source:
    return PolymarketTop10Source(settings, client_factory=lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=parents)),
        trust_env=False,
    ))


class PolymarketSharedBudgetTests(IsolatedAsyncioTestCase):
    async def test_borrows_configured_pool_when_only_one_of_twenty_parents_returns(self) -> None:
        # Given a short response with a complete parent larger than the former digest cap.
        title = "\u754c" * 2200
        source = offline_source(PolymarketSettings(top_n=20), [{**binary_parent(), "title": title}])
        try:
            # When the configured twenty-parent pool admits the original block.
            observation = await source.fetch_observation(None)
        finally:
            await source.aclose()
        # Then the complete title, URL, statistics and quote share the configured pool.
        self.assertEqual(digest_text(observation.original_batch), (
            f"Polymarket \u00b7 TOP 20\n\n01 \u00b7 {title} "
            "(https://polymarket.com/event/signal-arrival)\nVol\uff1a120.5 \u00b7 Mkts\uff1a1/1\n"
            "- Will the signal arrive? \u2014 25.50%"
        ))

    async def test_rejects_title_when_shared_pool_exceeds_serialized_engine_cap(self) -> None:
        # Given titles whose duplicated presentation or JSON escaping exceeds the model cap.
        for unit, count in (("x", 140000), ("\u754c", 50000), ('"\u754c\x01', 14000)):
            with self.subTest(unit=unit):
                source = offline_source(PolymarketSettings(event_budget_bytes=100000), [
                    {"id": "large", "title": unit * count},
                ])
                try:
                    # When the mandatory title fits plaintext but cannot become an input event.
                    with self.assertRaises(SourceError) as raised:
                        await source.fetch_observation(None)
                    # Then the model limit is a source limit failure before any LLM work exists.
                    self.assertEqual(raised.exception.code, "limit")
                finally:
                    await source.aclose()

    async def test_omits_details_when_shared_pool_exceeds_serialized_engine_cap(self) -> None:
        # Given oversized optional JSON beside a healthy sibling under a large plaintext pool.
        for unit, count in (("x", 140000), ("\u754c", 50000), ('"\u754c\x01', 14000)):
            with self.subTest(unit=unit):
                source = offline_source(PolymarketSettings(event_budget_bytes=100000), [
                    {**binary_parent(), "id": "large", "title": "Large details",
                     "markets": [quoted_market(question=unit * count)]},
                    binary_parent(),
                ])
                try:
                    # When whole detail blocks are admitted in rank order against both caps.
                    observation = await source.fetch_observation(None)
                finally:
                    await source.aclose()
                # Then output omits the oversized block while candidates retain its original labels.
                self.assertEqual(digest_text(observation.original_batch), (
                    "Polymarket \u00b7 TOP 10\n\n01 \u00b7 Large details "
                    "(https://polymarket.com/event/signal-arrival)\n\n02 \u00b7 Signal arrival "
                    "(https://polymarket.com/event/signal-arrival)\n"
                    "Vol\uff1a120.5 \u00b7 Mkts\uff1a1/1\n"
                    "- Will the signal arrive? \u2014 25.50%"
                ))
                assert observation.render_plan is not None
                child, = observation.render_plan.parents[0].children
                self.assertEqual(child.label, unit * count)
                self.assertEqual(observation.render_plan.parents[0].detail_lines,
                                 ("Vol\uff1a120.5 \u00b7 Mkts\uff1a1/1",))
                self.assertLessEqual(len(
                    observation.original_batch.events[0].model_dump_json().encode("utf-8"),
                ), MAX_EVENT_BYTES)

    async def test_measures_serializer_when_escaped_title_reaches_global_boundary(self) -> None:
        # Given actual UTF-8, quote and control serialization in both text and presentation.
        seed = '"\u754c\x01'
        prefix = "Polymarket \u00b7 TOP 10\n\n01 \u00b7 "
        reference = SourceEvent(
            external_id="polymarket-top10:v1:1:" + sha256(b'["large"]').hexdigest(),
            content=TextContent(text=prefix + seed, presentation=TextPresentation(spans=(
                TextSpan(text="Polymarket \u00b7 TOP 10", bold=True),
                TextSpan(text="\n\n01 \u00b7 "),
                TextSpan(text=seed, bold=True),
            ))),
        )
        serialized = reference.model_dump_json().encode("utf-8")
        self.assertEqual(serialized.count("\u754c".encode("utf-8")), 2)
        self.assertEqual(serialized.count(b'\\"'), 2)
        self.assertEqual(serialized.count(b"\\u0001"), 2)
        padding = (MAX_EVENT_BYTES - len(serialized)) // 2
        for extra in (0, 1):
            with self.subTest(extra=extra):
                title = seed + "x" * (padding + extra)
                source = offline_source(PolymarketSettings(event_budget_bytes=100000), [
                    {"id": "large", "title": title},
                ])
                try:
                    # When one extra plaintext byte adds two serialized bytes across the cap.
                    if extra:
                        with self.assertRaises(SourceError) as raised:
                            await source.fetch_observation(None)
                        self.assertEqual(raised.exception.code, "limit")
                    else:
                        observation = await source.fetch_observation(None)
                        # Then only the complete fitting core becomes a future input event.
                        self.assertEqual(digest_text(observation.original_batch), prefix + title)
                        event = observation.original_batch.events[0]
                        self.assertEqual(len(event.model_dump_json().encode("utf-8")),
                                         len(serialized) + 2 * padding)
                finally:
                    await source.aclose()

    async def test_counts_final_utf8_when_detail_block_fits_exactly_or_exceeds_by_one(self) -> None:
        # Given multibyte titles filling default and custom configured pools exactly.
        for top_n, contribution in ((10, 500), (20, 500), (100, 500), (20, 73)):
            budget = top_n * contribution
            prefix = f"Polymarket \u00b7 TOP {top_n}\n\n01 \u00b7 "
            link = " (https://polymarket.com/event/signal-arrival)"
            details = ("\nVol\uff1a120.5 \u00b7 Mkts\uff1a1/1\n"
                       "- Will the signal arrive? \u2014 25.50%")
            room = budget - len((prefix + link + details).encode("utf-8"))
            title = "\u754c" * (room // 3) + "x" * (room % 3)
            for extra in (0, 1):
                with self.subTest(top_n=top_n, contribution=contribution, extra=extra):
                    selected = title + "x" * extra
                    source = offline_source(PolymarketSettings(
                        top_n=top_n, event_budget_bytes=contribution,
                    ), [{**binary_parent(), "title": selected}])
                    try:
                        # When all plaintext fragments compete for the shared budget.
                        observation = await source.fetch_observation(None)
                    finally:
                        await source.aclose()
                    # Then exact fits retain details; one extra byte omits the whole block.
                    expected = prefix + selected + link + (details if extra == 0 else "")
                    self.assertEqual(digest_text(observation.original_batch), expected)
                    if extra == 0:
                        self.assertEqual(len(expected.encode("utf-8")), budget)
                    assert observation.render_plan is not None
                    self.assertEqual(observation.render_plan.max_text_bytes, budget)

    async def test_borrows_shared_pool_when_ranked_blocks_have_unequal_sizes(self) -> None:
        # Given a first block above 500 bytes, an oversized middle block and a small last block.
        questions = ("\u754c" * 200, "Oversized " * 1000, "Will the signal arrive?")
        parents: list[WireObject] = [
            {**binary_parent(), "id": str(rank), "title": f"Parent {rank}",
             "markets": [quoted_market(question=question)]}
            for rank, question in enumerate(questions, 1)
        ]
        source = offline_source(PolymarketSettings(event_budget_bytes=100), parents)
        try:
            # When whole blocks are allocated in their original rank order.
            observation = await source.fetch_observation(None)
        finally:
            await source.aclose()
        # Then the first parent borrows space and omission leaves room for the later sibling.
        expected = "Polymarket \u00b7 TOP 10" + "".join(
            f"\n\n{rank:02d} \u00b7 Parent {rank} (https://polymarket.com/event/signal-arrival)"
            + (f"\nVol\uff1a120.5 \u00b7 Mkts\uff1a1/1\n- {question} \u2014 25.50%"
               if rank != 2 else "")
            for rank, question in enumerate(questions, 1)
        )
        self.assertEqual(digest_text(observation.original_batch), expected)
        assert observation.render_plan is not None
        self.assertEqual([len(parent.children) for parent in observation.render_plan.parents],
                          [1, 1, 1])

    async def test_uses_configured_pool_when_returned_page_is_empty(self) -> None:
        # Given empty pages whose header and message fit only some configured products.
        for top_n, contribution, fits in ((10, 4, False), (20, 4, True), (100, 1, True)):
            with self.subTest(top_n=top_n, contribution=contribution):
                source = offline_source(PolymarketSettings(
                    top_n=top_n, event_budget_bytes=contribution,
                ), [])
                try:
                    # When no parents return, their configured contribution still funds the text.
                    if fits:
                        observation = await source.fetch_observation(None)
                        # Then the full empty message survives without a title render plan.
                        self.assertEqual(digest_text(observation.original_batch),
                                         f"Polymarket \u00b7 TOP {top_n}\n\n"
                                         "No active events available.")
                        self.assertIsNone(observation.render_plan)
                    else:
                        with self.assertRaises(SourceError) as raised:
                            await source.fetch_observation(None)
                        # Then an undersized product rejects even the empty digest.
                        self.assertEqual(raised.exception.code, "limit")
                finally:
                    await source.aclose()

    async def test_forwards_custom_budget_when_factory_builds_source(self) -> None:
        # Given a factory default differing from explicit source options.
        settings = PolymarketSettings(top_n=100, event_budget_bytes=900)
        options = PolymarketTop10Options(top_n=20, event_budget_bytes=300)
        source = PolymarketTop10Factory(settings).create(options)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(
            200, json=[{"id": "large", "title": "x" * 6000}],
        )), trust_env=False)
        try:
            # When the real factory-created source renders above the explicit 6000-byte product.
            with (patch.object(source, "_new_client", return_value=client),
                  self.assertRaises(SourceError) as raised):
                await source.fetch_observation(None)
            # Then forwarding both options enforces the custom cap instead of either default.
            self.assertEqual(raised.exception.code, "limit")
        finally:
            await source.aclose()
