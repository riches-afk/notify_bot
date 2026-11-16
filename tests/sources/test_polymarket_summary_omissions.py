from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import SourceEvent, TextContent
from relay_engine.domain.polymarket import PolymarketSettings
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import polymarket_source, response
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    digest_text,
    moneyline,
    nomination_parent,
    nominee,
    sports_parent,
)


class PolymarketSummaryOmissionTests(IsolatedAsyncioTestCase):
    async def test_reports_one_of_four_markets_when_only_full_game_winner_is_selected(self) -> None:
        """Given a main market and three excluded markets; When fetched; Then disclose 1/4."""
        with https_server() as server:
            server.enqueue(response([sports_parent()]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertIn("Markets shown: 1/4", text.splitlines())
        self.assertEqual(text.count("%"), 2)

    async def test_counts_all_children_when_only_three_of_five_nominees_are_eligible(self) -> None:
        """Given three eligible and two inactive nominees; When fetched; Then disclose 3/5."""
        parent = nomination_parent([
            nominee("1", "Candidate A", ("0.5", "0.5")),
            nominee("2", "Candidate B", ("0.3", "0.7")),
            nominee("3", "Candidate C", ("0.1", "0.9")),
            {**nominee("4", "Archived candidate", ("0.8", "0.2")), "archived": True},
            {**nominee("5", "Inactive candidate", ("0.9", "0.1")), "active": False},
        ])
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertIn("Markets shown: 3/5", text.splitlines())
        self.assertEqual(text.count("%"), 3)
        self.assertNotRegex(text, r"Archived candidate|Inactive candidate|\bOthers?\b")

    async def test_omits_count_note_when_all_original_markets_are_selected(self) -> None:
        """Given one original eligible market; When fetched; Then show quotes without omission."""
        parent: WireObject = {**sports_parent(), "markets": [moneyline()]}
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertIn("25.50%", text)
        self.assertNotIn("Markets shown:", text)

    async def test_omits_all_notes_when_parent_details_fall_back(self) -> None:
        """Given unknown, ambiguous or malformed details; When fetched; Then retain only core."""
        parents: tuple[WireObject, ...] = (
            {**sports_parent(), "sport": {"sport": "unknown"}},
            {**sports_parent(), "markets": [moneyline(), {**moneyline(), "id": "other-main"}]},
            {**sports_parent(), "markets": [{**moneyline(), "outcomePrices": "bad-canary"}]},
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for index, parent in enumerate(parents):
                    with self.subTest(case=index):
                        server.enqueue(response([{**parent, "title": "Fallback core"}]))
                        batch = await source.fetch(None)
                        self.assertEqual(digest_text(batch).splitlines()[1:], ["1. Fallback core"])

    async def test_drops_whole_block_when_count_note_exceeds_caller_byte_budget(self) -> None:
        """Given a cap fitting detail without its count; When fetched; Then keep only core."""
        with https_server() as server:
            server.enqueue(response([sports_parent()]))
            async with polymarket_source(server) as source:
                known = await source.fetch(None)
            without_count = "\n".join(
                line for line in digest_text(known).splitlines()
                if not line.startswith("Markets shown:")
            )
            self.assertIn("25.50%", without_count)
            fitting = SourceEvent(external_id=known.events[0].external_id,
                                  content=TextContent(text=without_count))
            cap = len(fitting.model_dump_json().encode("utf-8"))
            server.enqueue(response([sports_parent()]))
            async with polymarket_source(server, PolymarketSettings(max_event_bytes=cap)) as source:
                batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).splitlines()[1:], ["1. Steelers vs. Bengals"])
        self.assertLessEqual(len(batch.events[0].model_dump_json().encode("utf-8")), cap)

    async def test_drops_whole_block_when_count_note_exceeds_plaintext_byte_budget(self) -> None:
        """Given a 6000-byte detail without its count; When fetched; Then keep the complete core."""
        parent = sports_parent()
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                known = await source.fetch(None)
                without_count = "\n".join(
                    line for line in digest_text(known).splitlines()
                    if not line.startswith("Markets shown:")
                )
                self.assertIn("25.50%", without_count)
                title = "Steelers vs. Bengals" + "x" * (6000 - len(without_count.encode("utf-8")))
                server.enqueue(response([{**parent, "title": title}]))
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertEqual(text.splitlines()[1:], [f"1. {title}"])
        self.assertLessEqual(len(text.encode("utf-8")), 6000)
