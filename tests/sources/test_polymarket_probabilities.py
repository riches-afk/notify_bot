import hashlib
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import JsonValue, TextContent
from relay_engine.domain.polymarket import format_probability
from relay_engine.domain.polymarket_parsing import parse_parent
from relay_engine.domain.polymarket_types import ParsedParent
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response


class PolymarketProbabilityTests(IsolatedAsyncioTestCase):
    async def test_keeps_title_only_when_multiple_parents_have_unverified_markets(self) -> None:
        """Given unverified parent/market prices; When fetched; Then preserve only ranked cores."""
        first, second = event("2", "First parent"), event("1", "Second parent")
        first["volume24hr"], second["volume24hr"] = 1, 999
        first["markets"] = [
            {"closed": False, "question": "Mayor winner?", "groupItemTitle": "Unused heading",
             "outcomes": '["Candidate (A)", "Candidate B", "Other"]',
             "outcomePrices": '["0.125", "0.25", "0.50"]'},
            {"closed": False, "question": "Runner-up?", "outcomes": '["Yes", "No"]',
             "outcomePrices": '["0.17", "0.83"]'},
        ]
        second["markets"] = [
            {"closed": False, "question": "Council winner?", "outcomes": '["Yes", "No"]',
             "outcomePrices": '["0.61", "0.39"]'},
        ]
        with https_server() as server:
            server.enqueue(response([first, second]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        self.assertEqual(len(batch.events), 1)
        content = batch.events[0].content
        assert isinstance(content, TextContent)
        self.assertIn("Polymarket · TOP 10", content.text)
        self.assertEqual(content.text.split("\n\n")[1:], [
            "01 · First parent (https://polymarket.com/event/event-2)\nVol：1 · Mkts：0/2",
            "02 · Second parent (https://polymarket.com/event/event-1)\nVol：999 · Mkts：0/1",
        ])

    async def test_formats_percentages_when_prices_include_numbers_endpoints_and_small_values(
        self,
    ) -> None:
        """Given mixed numeric wire values; When parsed/formatted; Then keep raw two-decimal %."""
        parent = parse_parent({"markets": [{
            "closed": False, "question": "Price boundaries?",
            "outcomes": '["Impossible", "Certain", "Tiny", "Rounded up", "Rounded down"]',
            "outcomePrices": '["0", 1, "0.00001", 0.123456, "0.876543"]',
        }]})
        assert isinstance(parent, ParsedParent)
        quotes = parent.markets[0].quotes
        assert quotes is not None
        for quote, expected in zip(
            quotes,
            ("0.00%", "100.00%", "0.00%", "12.35%", "87.65%"), strict=True,
        ):
            with self.subTest(label=quote.label):
                self.assertEqual(format_probability(quote.price), expected)

    async def test_keeps_title_only_when_market_question_is_unavailable(self) -> None:
        """Given missing/null questions without proof; When fetched; Then omit group details."""
        names: tuple[dict[str, JsonValue], ...] = ({}, {"question": None})
        with https_server() as server:
            async with polymarket_source(server) as source:
                for name in names:
                    with self.subTest(name=name):
                        parent = event("1")
                        parent["markets"] = [{
                            **name, "closed": False, "groupItemTitle": "Group candidate",
                            "outcomes": '["Win", "Lose"]', "outcomePrices": '["0.4", "0.6"]',
                        }]
                        server.enqueue(response([parent]))
                        batch = await source.fetch(None)
                        content = batch.events[0].content
                        assert isinstance(content, TextContent)
                        self.assertEqual(content.text.split("\n\n")[1:], [
                            "01 · Parent event (https://polymarket.com/event/event-1)\n"
                            "Vol：12.5 · Mkts：0/1",
                        ])

    async def test_keeps_title_only_when_market_names_are_unavailable(self) -> None:
        """Given unnamed markets without type proof; When fetched; Then do not invent groups."""
        parent = event("1")
        parent["markets"] = [
            {"closed": False, "outcomes": '["Win"]', "outcomePrices": '["0.11"]'},
            {"closed": False, "question": None, "groupItemTitle": None,
             "outcomes": '["Lose"]', "outcomePrices": '["0.22"]'},
        ]
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        content = batch.events[0].content
        assert isinstance(content, TextContent)
        self.assertEqual(content.text.split("\n\n")[1:], [
            "01 · Parent event (https://polymarket.com/event/event-1)\nVol：12.5 · Mkts：0/2",
        ])

    async def test_keeps_title_only_when_array_or_individual_prices_are_null(self) -> None:
        """Given missing prices without proof; When fetched; Then never invent probabilities."""
        prices: tuple[dict[str, JsonValue], ...] = (
            {}, {"outcomePrices": None}, {"outcomePrices": '[null, "0.38"]'},
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for price in prices:
                    with self.subTest(price=price):
                        parent = event("1")
                        parent["markets"] = [{
                            "closed": False, "question": "Missing quotes?",
                            "outcomes": '["Pending", "Quoted"]', **price,
                        }]
                        server.enqueue(response([parent]))
                        batch = await source.fetch(None)
                        content = batch.events[0].content
                        assert isinstance(content, TextContent)
                        self.assertEqual(content.text.split("\n\n")[1:], [
                            "01 · Parent event (https://polymarket.com/event/event-1)\n"
                            "Vol：12.5 · Mkts：0/1",
                        ])

    async def test_preserves_parent_only_output_when_market_is_not_explicitly_open(self) -> None:
        """Given closed/unknown statuses; When fetched; Then show no live market probabilities."""
        statuses: tuple[dict[str, JsonValue], ...] = ({"closed": True}, {}, {"closed": None})
        with https_server() as server:
            async with polymarket_source(server) as source:
                for status in statuses:
                    with self.subTest(status=status):
                        parent = event("1")
                        parent["markets"] = [{
                            **status, "question": "Hidden market", "outcomes": '["Hidden label"]',
                            "outcomePrices": '["0.99"]',
                        }]
                        server.enqueue(response([parent]))
                        batch = await source.fetch(None)
                        content = batch.events[0].content
                        assert isinstance(content, TextContent)
                        self.assertEqual(content.text.split("\n\n")[1:], [
                            "01 · Parent event (https://polymarket.com/event/event-1)\n"
                            "Vol：12.5 · Mkts：0/1",
                        ])

    async def test_preserves_parent_only_output_when_markets_or_outcomes_are_unavailable(
        self,
    ) -> None:
        """Given absent/null/empty nested data; When fetched; Then preserve title-only cores."""
        nested: tuple[dict[str, JsonValue], ...] = (
            {}, {"markets": None}, {"markets": []},
            {"markets": [{"closed": False, "question": "No outcomes"}]},
            {"markets": [{"closed": False, "outcomes": None}]},
            {"markets": [{"closed": False, "outcomes": "[]"}]},
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for fields in nested:
                    with self.subTest(fields=fields):
                        server.enqueue(response([{**event("1"), **fields}]))
                        batch = await source.fetch(None)
                        content = batch.events[0].content
                        assert isinstance(content, TextContent)
                        markets = fields.get("markets")
                        total = len(markets) if isinstance(markets, list) else 0
                        self.assertEqual(content.text.split("\n\n")[1:], [
                            "01 · Parent event (https://polymarket.com/event/event-1)\n"
                            f"Vol：12.5 · Mkts：0/{total}",
                        ])

    async def test_suppresses_digest_when_only_market_prices_change(self) -> None:
        """Given unchanged ordered parent IDs; When only prices change; Then advance nothing."""
        market: dict[str, JsonValue] = {
            "closed": False, "question": "Price change?", "outcomes": '["Up", "Down"]',
            "outcomePrices": '["0.2", "0.8"]',
        }
        with https_server() as server:
            async with polymarket_source(server) as source:
                server.enqueue(response([{**event("1"), "markets": [market]}]))
                baseline = await source.fetch(None)
                server.enqueue(response([{**event("1"), "markets": [
                    {**market, "outcomePrices": '["0.7", "0.3"]'},
                ]}]))
                batch = await source.fetch(baseline.checkpoint)
        self.assertEqual(batch.events, ())
        self.assertFalse(batch.has_checkpoint)
        self.assertIsNone(batch.checkpoint)

    async def test_keeps_v1_occurrence_identity_when_price_observations_are_retried(self) -> None:
        """Given the same durable baseline; When a changed ranking repeats; Then retain v1 IDs."""
        with https_server() as server:
            async with polymarket_source(server) as source:
                server.enqueue(response([event("1")]))
                baseline = await source.fetch(None)
                batches = []
                for prices in ('["0.2", "0.8"]', '["0.3", "0.7"]'):
                    parent = event("2")
                    parent["markets"] = [{
                        "id": "not-a-parent-id", "closed": False, "question": "Repeated?",
                        "outcomes": '["Up", "Down"]', "outcomePrices": prices,
                    }]
                    server.enqueue(response([parent, event("1")]))
                    batches.append(await source.fetch(baseline.checkpoint))
        signature = hashlib.sha256(b'["2","1"]').hexdigest()
        for batch in batches:
            self.assertTrue(batch.has_checkpoint)
            self.assertEqual(batch.checkpoint, {
                "version": 1, "last_signature": signature, "revision": 2,
            })
            self.assertEqual(len(batch.events), 1)
            self.assertEqual(batch.events[0].external_id, f"polymarket-top10:v1:2:{signature}")
