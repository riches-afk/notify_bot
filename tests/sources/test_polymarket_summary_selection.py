import re
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import JsonValue
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import polymarket_source, response
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    binary_parent,
    categorical_parent,
    digest_text,
    option_market,
    quoted_market,
)


class PolymarketSummarySelectionTests(IsolatedAsyncioTestCase):
    async def test_selects_actual_yes_when_original_singleton_is_binary(self) -> None:
        """Given reversed mixed-case labels; When fetched; Then show one real Yes quote."""
        headings: tuple[WireObject, ...] = ({"groupItemTitle": "Signal"}, {}, {"question": None})
        for heading in headings:
            with self.subTest(heading=heading), https_server() as server:
                market: WireObject = {**quoted_market(), "outcomes": '[" no ", " yEs "]',
                                      "outcomePrices": [0.9, "0.12345"], **heading}
                server.enqueue(response([{**binary_parent(), "markets": [market]}]))
                async with polymarket_source(server) as source:
                    batch = await source.fetch(None)
                text = digest_text(batch)
                expected = heading.get("groupItemTitle", "Will the signal arrive?")
                if "question" in heading:
                    expected = "Signal arrival"
                self.assertIn(f"{expected} (market-implied probabilities):\n  yEs: 12.34%", text)
                self.assertEqual(re.findall(r"\d+\.\d+%", text), ["12.34%"])

    async def test_selects_three_options_when_actual_yes_prices_tie(self) -> None:
        """Given nonpolitical options; When fetched; Then rank Yes prices with ordinal ties."""
        parent = categorical_parent([
            option_market("low", "Red", ("0.0085", "0.9915")),
            option_market("first-tie", "Blue", ("0.1655", "0.8345")),
            {**option_market("high", "Green", ("0.3705", "0.6295")),
             "outcomes": ["No", "Yes"], "outcomePrices": ["0.6295", "0.3705"]},
            option_market("second-tie", "Amber", ("0.1655", "0.8345")),
            option_market("third-tie", "Other", ("0.1655", "0.8345")),
        ])
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertEqual(re.findall(r"^(.+) \(market-implied probabilities\):", text, re.M),
                         ["Green", "Blue", "Amber"])
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["37.05%", "16.55%", "16.55%"])

    async def test_retains_categorical_kind_when_only_one_original_option_is_quoted(self) -> None:
        """Given unavailable siblings; When fetched; Then retain the surviving option label."""
        changes: tuple[WireObject, ...] = (
            {"active": False}, {"closed": True}, {"archived": True},
            {"acceptingOrders": False}, {"outcomePrices": None},
            {"outcomePrices": '[null, "0.2"]'}, {"outcomePrices": "bad-price"},
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for fields in changes:
                    with self.subTest(fields=fields):
                        parent = categorical_parent([
                            {**option_market("hidden", "Red", ("0.99", "0.01")), **fields},
                            option_market("shown", "Blue", ("0.37", "0.63")),
                        ])
                        server.enqueue(response([parent]))
                        batch = await source.fetch(None)
                        text = digest_text(batch)
                        self.assertIn("Blue (market-implied probabilities):\n  Yes: 37.00%", text)
                        self.assertIn("Markets shown: 1/2", text)
                        self.assertEqual(text.count("%"), 1)

    async def test_uses_unknown_questions_when_original_group_evidence_conflicts(self) -> None:
        """Given incomplete membership or structure; When fetched; Then never infer a category."""
        changes: tuple[WireObject, ...] = (
            {"negRisk": None}, {"negRisk": False}, {"negRiskMarketID": None},
            {"negRiskMarketID": "different"}, {"groupItemTitle": " "},
            {"groupItemTitle": "Blue"}, {"question": "An unrelated question?"},
            {"question": "Will RedRed be selected?"},
            {"question": "Will Red or Red be selected?"},
            {"question": None}, {"outcomes": ["Up", "Down"]},
            {"description": None}, {"description": "Different rules."},
            {"description": "Red and Red determine the result."},
        )
        parents: list[WireObject] = [categorical_parent([
            {**option_market("red", "Red", ("0.6", "0.4")), **fields},
            option_market("blue", "Blue", ("0.3", "0.7")),
        ]) for fields in changes]
        parents.extend({**categorical_parent([
            option_market("red", "Red", ("0.6", "0.4")),
            option_market("blue", "Blue", ("0.3", "0.7")),
        ]), **fields} for fields in (
            {"negRisk": False}, {"negRiskMarketID": " "}, {"negRiskMarketID": "other"},
        ))
        with https_server() as server:
            async with polymarket_source(server) as source:
                for index, parent in enumerate(parents):
                    with self.subTest(case=index):
                        server.enqueue(response([parent]))
                        batch = await source.fetch(None)
                        text = digest_text(batch)
                        self.assertIn("Will the selected color be Blue? (market-implied", text)
                        self.assertNotIn("\nBlue (market-implied", text)

    async def test_accepts_descriptions_when_only_verified_option_spans_vary(self) -> None:
        """Given common or option-substituted rules; When fetched; Then retain category evidence."""
        for template in (None, "The published result decides.", "The result selects {label}."):
            with self.subTest(template=template), https_server() as server:
                markets: list[JsonValue] = [
                    {**option_market(label, label, ("0.4", "0.6")),
                     "description": template.format(label=label) if template else None}
                    for label in ("Red", "Blue")
                ]
                server.enqueue(response([categorical_parent(markets)]))
                async with polymarket_source(server) as source:
                    batch = await source.fetch(None)
                text = digest_text(batch)
                self.assertIn("\nRed (market-implied", text)
                self.assertIn("\nBlue (market-implied", text)

    async def test_ranks_unknown_children_when_volumes_are_zero_missing_or_tied(self) -> None:
        """Given mixed structures and volume metadata; When fetched; Then keep full questions."""
        markets: list[JsonValue] = [
            {**quoted_market("missing", "Missing volume?"), "volume24hr": None},
            {**quoted_market("zero", "Zero volume?"), "volume24hr": 0},
            {**quoted_market("first", "First tied volume?"), "volume24hr": 10},
            {**quoted_market("second", "Second tied volume?"), "volume24hr": 10},
            {**quoted_market("later", "Later missing volume?"), "volume24hr": None},
        ]
        with https_server() as server:
            server.enqueue(response([{**binary_parent(), "markets": markets}]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertEqual(re.findall(r"^(.+) \(market-implied probabilities\):", text, re.M),
                         ["First tied volume?", "Second tied volume?", "Zero volume?"])
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["25.50%"] * 3)

    async def test_selects_supplied_outcome_when_singleton_is_not_yes_no(self) -> None:
        """Given tied nonbinary outcomes; When fetched; Then retain original outcome-index ties."""
        market: WireObject = {
            **quoted_market(question="Which signal arrives?"),
            "outcomes": ["Quiet", "Light", "Sound"], "outcomePrices": ["0.1", "0.7", "0.7"],
        }
        with https_server() as server:
            server.enqueue(response([{**binary_parent(), "markets": [market]}]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertIn("Which signal arrives? (market-implied probabilities):\n  Light: 70.00%",
                      text)
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["70.00%"])

    async def test_ignores_unused_metadata_when_topic_extras_are_malformed(self) -> None:
        """Given arbitrary specialty/ordinal extras; When fetched; Then generic evidence wins."""
        extras: WireObject = {"sport": [], "electionType": {}, "sportsMarketType": 42,
                              "groupItemThreshold": [], "sortBy": {}, "endDate": False}
        parent = {**categorical_parent([
            {**option_market("red", "Red", ("0.6", "0.4")), **extras},
            {**option_market("blue", "Blue", ("0.3", "0.7")), **extras},
        ]), **extras, "title": "Unrelated topic"}
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                with self.assertNoLogs(level="ERROR"):
                    batch = await source.fetch(None)
        self.assertIn("\nRed (market-implied", digest_text(batch))
        self.assertIn("\nBlue (market-implied", digest_text(batch))

    async def test_excludes_all_duplicate_ids_when_healthy_missing_ids_survive(self) -> None:
        """Given duplicate IDs including inactive children; When fetched; Then exclude both."""
        parent = categorical_parent([
            option_market("duplicate", "Red", ("0.9", "0.1")),
            {**option_market("duplicate", "Blue", ("0.8", "0.2")), "active": False},
            {**option_market("unused", "Green", ("0.4", "0.6")), "id": None},
        ])
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        text = digest_text(batch)
        self.assertIn("Will the selected color be Green? (market-implied", text)
        self.assertEqual(re.findall(r"\d+\.\d+%", text), ["40.00%"])
        self.assertIn("Markets shown: 1/3", text)

    async def test_uses_unknown_when_ordinals_supply_no_question_evidence(self) -> None:
        """Given labels and auxiliary ordinals alone; When fetched; Then do not infer a ladder."""
        parent: WireObject = {
            **binary_parent(), "title": "Numbers in a title cannot prove a family", "markets": [
            {**quoted_market(str(index), "Will a signal arrive soon?"),
             "groupItemTitle": str(index * 100), "groupItemThreshold": str(index)}
            for index in range(2)
        ]}
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).count("Will a signal arrive soon? (market-implied"), 2)
