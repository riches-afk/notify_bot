import hashlib
import json
import re
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    digest_text,
    moneyline,
    nomination_parent,
    nominee,
    sports_parent,
)


class PolymarketSummaryBudgetTests(IsolatedAsyncioTestCase):
    async def test_keeps_digest_bounded_when_many_props_surround_the_main_market(self) -> None:
        """Given hundreds of priced props; When fetched; Then detail stays bounded to the winner."""
        props: list[JsonValue] = [
            {**moneyline(), "id": f"prop-{index}", "sportsMarketType": "team_touchdowns",
             "question": f"Excluded touchdown prop {index}?", "outcomePrices": '["0.99", "0.01"]'}
            for index in range(200)
        ]
        parent: WireObject = {**sports_parent(), "markets": [*props, moneyline()]}
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertLessEqual(len(text.encode("utf-8")), 6000)
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["25.50%", "74.50%"])
        self.assertLessEqual(text.count("%"), 6)
        self.assertNotIn("Excluded touchdown prop", text)

    async def test_limits_candidate_markets_when_nomination_group_has_many_quotes(self) -> None:
        """Given eight eligible candidates; When fetched; Then keep at most three candidates."""
        parent = nomination_parent([
            nominee(str(index), f"Candidate {index}", (f"0.{index}", f"0.{10 - index}"))
            for index in range(1, 9)
        ])
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertEqual(re.findall(r"Candidate \d+", text),
                         ["Candidate 8", "Candidate 7", "Candidate 6"])
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["80.00%", "70.00%", "60.00%"])
        self.assertLessEqual(text.count("%"), 6)

    async def test_reserves_all_ten_titles_when_utf8_details_exceed_remaining_budget(self) -> None:
        """Given long Chinese titles and detail blocks; When fetched; Then preserve every base."""
        identifiers = ("9", "1", "8", "2", "7", "3", "6", "4", "5", "0")
        parents: list[WireObject] = []
        expected = []
        for rank, identifier in enumerate(identifiers, 1):
            title = identifier + ":" + "\u6bd4\u8d5b" * 80
            parents.append({
                **nomination_parent([nominee("child", "\u5019\u9009" * 350, ("0.4", "0.6"))]),
                "id": identifier, "title": title, "volume24hr": 1000 - rank,
            })
            expected.append(f"{rank}. {title}")
        with https_server() as server:
            server.enqueue(response(parents))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertLessEqual(len(text.encode("utf-8")), 6000)
        self.assertEqual(text.splitlines()[1:], expected)

    async def test_drops_whole_block_when_one_question_exceeds_plaintext_budget(self) -> None:
        """Given an oversized question and a healthy sibling; When fetched; Then omit the block."""
        parent = nomination_parent([nominee("long", "Candidate " + "x" * 6500, ("0.4", "0.6"))])
        with https_server() as server:
            server.enqueue(response([parent, sports_parent()]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertLessEqual(len(text.encode("utf-8")), 6000)
        first, healthy = text.split("2. Steelers vs. Bengals", 1)
        self.assertEqual(first.splitlines()[1:], ["1. Republican Presidential Nominee 2028"])
        self.assertNotIn("Candidate ", text)
        self.assertRegex(healthy, r"Steelers[^\w\n]*25\.50%")
        self.assertRegex(healthy, r"Bengals[^\w\n]*74\.50%")

    async def test_drops_details_when_caller_cap_fits_only_the_base(self) -> None:
        """Given a cap measured on the same core; When detail is added; Then fit title-only."""
        parent = sports_parent()
        with https_server() as server:
            server.enqueue(response([{"id": parent["id"], "title": parent["title"]}]))
            async with polymarket_source(server) as source:
                base = await source.fetch(None)
            cap = len(base.events[0].model_dump_json().encode("utf-8"))
            server.enqueue(response([parent]))
            async with polymarket_source(server, PolymarketSettings(max_event_bytes=cap)) as source:
                batch = await source.fetch(None)
        self.assertEqual(batch.events[0].content, base.events[0].content)
        self.assertLessEqual(len(batch.events[0].model_dump_json().encode("utf-8")), cap)

    async def test_rejects_limit_when_title_base_alone_exceeds_caller_cap(self) -> None:
        """Given a complete title larger than the caller cap; When fetched; Then fail, never cut."""
        with https_server() as server:
            server.enqueue(response([event("large-core", "Full title " + "x" * 1000)]))
            async with polymarket_source(server, PolymarketSettings(max_event_bytes=250)) as source:
                with self.assertRaises(SourceError) as raised:
                    await source.fetch(None)
        self.assertEqual(raised.exception.code, "limit")

    async def test_preserves_v1_occurrence_identity_when_selected_summary_changes(self) -> None:
        """Given one durable baseline; When rankings repeat with new prices; Then keep v1 ID."""
        checkpoint: dict[str, JsonValue] = {
            "version": 1, "last_signature": hashlib.sha256(b'["prior"]').hexdigest(),
            "revision": 4,
        }
        ids = ["1258853", "unclassified"]
        signature = hashlib.sha256(json.dumps(ids, separators=(",", ":")).encode()).hexdigest()
        with https_server() as server:
            async with polymarket_source(server) as source:
                for prices in ('["0.255", "0.745"]', '["0.3", "0.7"]'):
                    with self.subTest(prices=prices):
                        parent: WireObject = {
                            **sports_parent(),
                            "markets": [{**moneyline(), "outcomePrices": prices}],
                        }
                        server.enqueue(response([parent, event("unclassified")]))
                        batch = await source.fetch(checkpoint)
                        self.assertTrue(batch.has_checkpoint)
                        self.assertEqual(batch.checkpoint, {
                            "version": 1, "last_signature": signature, "revision": 5,
                        })
                        self.assertEqual(batch.events[0].external_id,
                                         f"polymarket-top10:v1:5:{signature}")

    async def test_suppresses_observation_when_only_selected_probabilities_change(self) -> None:
        """Given unchanged ordered IDs in v1 state; When prices change; Then emit nothing."""
        checkpoint: dict[str, JsonValue] = {
            "version": 1, "last_signature": hashlib.sha256(b'["1258853","31875"]').hexdigest(),
            "revision": 8,
        }
        parent: WireObject = {
            **sports_parent(), "markets": [{**moneyline(), "outcomePrices": '["0.9", "0.1"]'}],
        }
        with https_server() as server:
            server.enqueue(response([
                parent, nomination_parent([nominee("561974", "J.D. Vance", ("0.42", "0.58"))]),
            ]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(checkpoint)
        self.assertEqual(batch.events, ())
        self.assertFalse(batch.has_checkpoint)
        self.assertIsNone(batch.checkpoint)
