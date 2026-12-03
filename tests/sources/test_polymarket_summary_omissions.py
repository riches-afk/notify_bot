from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import SourceEvent, TextContent, TextPresentation
from relay_engine.domain.polymarket import PolymarketSettings
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import polymarket_source, response
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    binary_parent,
    categorical_parent,
    digest_text,
    option_market,
    quoted_market,
    unknown_parent,
)


class PolymarketSummaryOmissionTests(IsolatedAsyncioTestCase):
    async def test_reports_raw_count_when_only_one_unknown_child_is_eligible(self) -> None:
        """Given one eligible original child; When fetched; Then disclose the raw 1/4 count."""
        with https_server() as server:
            server.enqueue(response([unknown_parent()]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertIn("Vol：120.5 · Mkts：1/4", text.splitlines())
        self.assertEqual(text.count("%"), 1)

    async def test_counts_all_children_when_only_three_of_five_options_are_eligible(self) -> None:
        """Given three eligible and two inactive options; When fetched; Then disclose 3/5."""
        parent = categorical_parent([
            option_market("1", "Red", ("0.5", "0.5")),
            option_market("2", "Blue", ("0.3", "0.7")),
            option_market("3", "Green", ("0.1", "0.9")),
            {**option_market("4", "Amber", ("0.8", "0.2")), "archived": True},
            {**option_market("5", "Other", ("0.9", "0.1")), "active": False},
        ])
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertIn("Vol：90.5 · Mkts：3/5", text.splitlines())
        self.assertEqual(text.count("%"), 3)
        self.assertNotRegex(text, r"Amber|Other")

    async def test_displays_count_when_all_original_markets_are_selected(self) -> None:
        """Given one original eligible market; When fetched; Then show the explicit 1/1 count."""
        parent = binary_parent()
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertIn("25.50%", text)
        self.assertIn("Mkts：1/1", text)

    async def test_retains_known_metadata_when_parent_has_no_displayable_markets(self) -> None:
        """Given empty or invalid summaries; When fetched; Then only parseable metadata survives."""
        parents: tuple[WireObject, ...] = (
            {**binary_parent(), "markets": []},
            {**binary_parent(), "markets": [{**quoted_market(), "outcomePrices": None}]},
            {**binary_parent(), "slug": "../invalid"},
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for index, parent in enumerate(parents):
                    with self.subTest(case=index):
                        server.enqueue(response([{**parent, "title": "Fallback core"}]))
                        batch = await source.fetch(None)
                        expected = "01 · Fallback core"
                        if index < 2:
                            expected += (" (https://polymarket.com/event/signal-arrival)\n"
                                         f"Vol：120.5 · Mkts：0/{index}")
                        self.assertEqual(digest_text(batch).split("\n\n")[1:], [expected])

    async def test_drops_whole_block_when_count_note_exceeds_caller_byte_budget(self) -> None:
        """Given a cap fitting detail without its count; When fetched; Then keep only core."""
        with https_server() as server:
            server.enqueue(response([unknown_parent()]))
            async with polymarket_source(server) as source:
                known = await source.fetch(None)
            content = known.events[0].content
            assert isinstance(content, TextContent) and content.presentation is not None
            presentation = TextPresentation(spans=tuple(
                span.model_copy(update={"text": span.text.replace(" · Mkts：1/4", "")})
                for span in content.presentation.spans
            ))
            without_count = presentation.render_text()
            self.assertIn("25.50%", without_count)
            fitting = SourceEvent(
                external_id=known.events[0].external_id,
                content=TextContent(text=without_count, presentation=presentation),
            )
            cap = len(fitting.model_dump_json().encode("utf-8"))
            server.enqueue(response([unknown_parent()]))
            async with polymarket_source(server, PolymarketSettings(max_event_bytes=cap)) as source:
                batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).split("\n\n")[1:], [
            "01 · Signal arrival (https://polymarket.com/event/signal-arrival)",
        ])
        self.assertLessEqual(len(batch.events[0].model_dump_json().encode("utf-8")), cap)

    async def test_drops_whole_block_when_count_note_exceeds_plaintext_byte_budget(self) -> None:
        """Given details filling the pool without counts; When fetched; Then keep the core."""
        budget = 500 * 10
        parent = unknown_parent()
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                known = await source.fetch(None)
                without_count = digest_text(known).replace(" · Mkts：1/4", "")
                self.assertIn("25.50%", without_count)
                title = "Signal arrival" + "x" * (budget - len(without_count.encode("utf-8")))
                server.enqueue(response([{**parent, "title": title}]))
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertEqual(text.split("\n\n")[1:], [
            f"01 · {title} (https://polymarket.com/event/signal-arrival)",
        ])
        self.assertLessEqual(len(text.encode("utf-8")), budget)
