import re
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import JsonValue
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


class PolymarketSummarySelectionTests(IsolatedAsyncioTestCase):
    async def test_selects_full_game_winner_when_partial_markets_precede_it(self) -> None:
        """Given real half/quarter templates and a 99% prop; When fetched; Then select game only."""
        with https_server() as server:
            server.enqueue(response([sports_parent()]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertRegex(text, r"Steelers[^\w\n]*25\.50%")
        self.assertRegex(text, r"Bengals[^\w\n]*74\.50%")
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["25.50%", "74.50%"])
        self.assertNotRegex(text, r"1H Moneyline|1Q Moneyline|Spread:")

    async def test_keeps_only_title_when_multiple_full_game_winners_are_plausible(self) -> None:
        """Given two eligible main candidates; When fetched; Then do not choose by API order."""
        parent: WireObject = {
            **sports_parent(), "markets": [
                moneyline(), {**moneyline(), "id": "second-main",
                              "outcomePrices": '["0.8", "0.2"]'},
            ],
        }
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).splitlines()[1:], ["1. Steelers vs. Bengals"])

    async def test_keeps_only_title_when_explicit_game_settlement_evidence_is_missing(self) -> None:
        """Given a moneyline type and matching title alone; When fetched; Then reject inference."""
        parent: WireObject = {**sports_parent(), "description": None,
                              "markets": [{**moneyline(), "description": None}]}
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).splitlines()[1:], ["1. Steelers vs. Bengals"])

    async def test_keeps_only_title_when_full_game_type_has_partial_settlement_scope(self) -> None:
        """Given moneyline metadata contradicting first-half rules; When fetched; Then abstain."""
        parent = sports_parent()
        markets = parent["markets"]
        assert isinstance(markets, list)
        half = markets[0]
        assert isinstance(half, dict)
        parent["markets"] = [{**half, "sportsMarketType": "moneyline"}]
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).splitlines()[1:], ["1. Steelers vs. Bengals"])

    async def test_keeps_only_title_when_main_is_ineligible_but_props_are_open(self) -> None:
        """Given non-explicit eligibility or absent quotes; When fetched; Then never use props."""
        fields: tuple[WireObject, ...] = (
            {"active": False}, {"active": None}, {"closed": True}, {"closed": None},
            {"archived": True}, {"archived": None},
            {"acceptingOrders": False}, {"acceptingOrders": None},
            {"outcomePrices": None}, {"outcomePrices": '[null, "0.745"]'},
        )
        candidates = [{**moneyline(), **changes} for changes in fields]
        candidates.extend(
            {key: value for key, value in moneyline().items() if key != missing}
            for missing in ("active", "closed", "archived", "acceptingOrders", "outcomePrices")
        )
        prop = {**moneyline(), "id": "prop", "sportsMarketType": "team_touchdowns",
                "question": "Open touchdown prop?", "outcomePrices": '["0.99", "0.01"]'}
        with https_server() as server:
            async with polymarket_source(server) as source:
                for index, main in enumerate(candidates):
                    with self.subTest(case=index):
                        server.enqueue(response([{**sports_parent(), "markets": [main, prop]}]))
                        batch = await source.fetch(None)
                        self.assertEqual(digest_text(batch).splitlines()[1:],
                                         ["1. Steelers vs. Bengals"])

    async def test_keeps_only_title_when_sports_classification_is_unknown(self) -> None:
        """Given unknown sport or market type; When fetched; Then do not trust winner-like text."""
        parents: tuple[WireObject, ...] = (
            {**sports_parent(), "sport": {"sport": "unknown_sports_type"},
             "seriesSlug": "unknown-2026"},
            {**sports_parent(), "markets": [{**moneyline(), "sportsMarketType": "unknown"}]},
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for index, parent in enumerate(parents):
                    with self.subTest(case=index):
                        server.enqueue(response([parent]))
                        batch = await source.fetch(None)
                        self.assertEqual(digest_text(batch).splitlines()[1:],
                                         ["1. Steelers vs. Bengals"])

    async def test_selects_top_three_yes_quotes_when_nomination_ties_follow_api_order(self) -> None:
        """Given reversed YES labels and tied candidates; When fetched; Then rank actual quotes."""
        parent = nomination_parent([
            nominee("561978", "Donald Trump Jr.", ("0.0085", "0.9915")),
            nominee("561975", "Marco Rubio", ("0.1655", "0.8345")),
            {**nominee("561974", "J.D. Vance", ("0.3705", "0.6295")),
             "outcomes": '["No", "Yes"]', "outcomePrices": '["0.6295", "0.3705"]'},
            nominee("561979", "Ron DeSantis", ("0.1655", "0.8345")),
            nominee("561980", "Nikki Haley", ("0.1655", "0.8345")),
        ])
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        for name, percentage in (("J.D. Vance", "37.05"), ("Marco Rubio", "16.55"),
                                 ("Ron DeSantis", "16.55")):
            self.assertRegex(text, rf"(?s){re.escape(name)}.*?{re.escape(percentage)}%")
        self.assertLess(text.index("J.D. Vance"), text.index("Marco Rubio"))
        self.assertLess(text.index("Marco Rubio"), text.index("Ron DeSantis"))
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["37.05%", "16.55%", "16.55%"])
        self.assertNotRegex(text, r"Donald Trump Jr\.|Nikki Haley|\bNo\b|\bOthers?\b")

    async def test_excludes_unavailable_candidates_when_archived_duplicate_is_priced_higher(
        self,
    ) -> None:
        """Given archived 49%, inactive and unquoted nominees; When fetched; Then keep live YES."""
        vance = nominee("561974", "J.D. Vance", ("0.3705", "0.6295"))
        parent = nomination_parent([
            {**vance, "id": "archived-duplicate", "archived": True,
             "outcomePrices": '["0.49", "0.51"]'},
            {**nominee("inactive", "Inactive candidate", ("0.99", "0.01")), "active": False},
            {**nominee("closed", "Closed candidate", ("0.98", "0.02")), "closed": True},
            {**nominee("paused", "Paused candidate", ("0.97", "0.03")),
             "acceptingOrders": False},
            {**nominee("missing", "Unquoted candidate", ("0.96", "0.04")),
             "outcomePrices": '[null, "0.04"]'},
            vance,
        ])
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertRegex(text, r"(?s)J\.D\. Vance.*?37\.05%")
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["37.05%"])
        self.assertNotRegex(text, r"Inactive candidate|Closed candidate|Paused candidate|Unquoted")

    async def test_keeps_only_title_when_nomination_category_or_group_is_unverified(self) -> None:
        """Given generic negRisk or inconsistent group evidence; When fetched; Then abstain."""
        candidate = nominee("561974", "J.D. Vance", ("0.3705", "0.6295"))
        generic = nomination_parent([candidate])
        generic.pop("electionType")
        parents = (
            generic, {**nomination_parent([candidate]), "electionType": "Unknown election"},
            {**nomination_parent([candidate]), "negRiskMarketID": None},
            {**nomination_parent([candidate]), "negRisk": False},
            nomination_parent([{**candidate, "negRiskMarketID": "0x" + "f" * 64}]),
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for index, parent in enumerate(parents):
                    with self.subTest(case=index):
                        server.enqueue(response([parent]))
                        batch = await source.fetch(None)
                        self.assertEqual(digest_text(batch).splitlines()[1:],
                                         ["1. Republican Presidential Nominee 2028"])

    async def test_keeps_only_title_when_bitcoin_ordinals_cannot_prove_threshold_or_window(
        self,
    ) -> None:
        """Given overlapping BTC claims and ordinal fields; When fetched; Then invent nothing."""
        with https_server() as server:
            async with polymarket_source(server) as source:
                for question in (None, "Will Bitcoin reach $100,000 soon?"):
                    with self.subTest(question=question):
                        markets: list[JsonValue] = [
                            {"id": str(index), "active": True, "closed": False,
                             "archived": False, "acceptingOrders": True, "question": question,
                             "groupItemTitle": label, "groupItemThreshold": str(index),
                             "outcomes": '["Yes", "No"]', "outcomePrices": '["0.2", "0.8"]'}
                            for index, label in enumerate(("\u2191 100,000", "\u2191 97,500"))
                        ]
                        parent = {**event("1292829", "What price will Bitcoin hit in November?"),
                                  "negRisk": False, "markets": markets}
                        server.enqueue(response([parent]))
                        batch = await source.fetch(None)
                        self.assertEqual(digest_text(batch).splitlines()[1:],
                                         ["1. What price will Bitcoin hit in November?"])
