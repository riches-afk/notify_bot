import json
from unittest import IsolatedAsyncioTestCase

from pydantic import ValidationError

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.polymarket_wire import PolymarketMarket
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import nomination_parent, nominee


class PolymarketProbabilityBoundaryTests(IsolatedAsyncioTestCase):
    async def test_suppresses_digest_when_encoded_outcome_labels_are_malformed(self) -> None:
        """Given invalid labels and unchanged IDs; When fetched; Then log safely without advance."""
        invalid: tuple[JsonValue, ...] = (
            "private-not-json", "", " ", "{}", '"private-scalar"', "null", "12", "true",
            '[""]', '[" "]', json.dumps(["Valid", "\t"]), '[null]', '[true]', '[12]', '[{}]',
            '[[]]', '["Valid", 12]', ["private-raw-array"], {}, 12, True,
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                server.enqueue(response([event("1")]))
                baseline = await source.fetch(None)
                for index, outcomes in enumerate(invalid):
                    with self.subTest(case=index):
                        parent = event("1")
                        market: dict[str, JsonValue] = {
                            "closed": False, "question": "private-market-heading",
                            "outcomes": outcomes, "outcomePrices": None,
                        }
                        with self.assertRaises(ValidationError):
                            PolymarketMarket.model_validate(market)
                        parent["markets"] = [market]
                        server.enqueue(response([parent]))
                        with self.assertLogs(level="ERROR") as captured:
                            batch = await source.fetch(baseline.checkpoint)
                        self.assertEqual(batch.events, ())
                        self.assertFalse(batch.has_checkpoint)
                        self.assertIsNone(batch.checkpoint)
                        self.assertNotIn("private", "\n".join(captured.output))

    async def test_suppresses_digest_when_price_arrays_or_elements_are_malformed(self) -> None:
        """Given invalid prices and unchanged IDs; When fetched; Then log safely without advance."""
        invalid: tuple[JsonValue, ...] = (
            "private-not-json", "", " ", "{}", '"private-scalar"', "null", "0.5", "true",
            "[]", '["0.5"]', '["0.2", "0.3", "0.4"]', ["0.5", "0.5"], {}, 1, True,
            '[true, "0.5"]', '["0.5", false]', '[{}, "0.5"]', '[[], "0.5"]',
            '["private-price", "0.5"]', '["", "0.5"]', '[" ", "0.5"]',
            '["NaN", "0.5"]', '["Infinity", "0.5"]', '["-Infinity", "0.5"]',
            '[NaN, 0.5]', '[Infinity, 0.5]', '[-Infinity, 0.5]', '[1e999, 0.5]',
            '["-0.001", "0.5"]', '["1.001", "0.5"]', '[-0.001, 0.5]', '[0.5, 1.001]',
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                server.enqueue(response([event("1")]))
                baseline = await source.fetch(None)
                for index, prices in enumerate(invalid):
                    with self.subTest(case=index):
                        parent = event("1")
                        market: dict[str, JsonValue] = {
                            "closed": False, "question": "private-market-heading",
                            "outcomes": '["Up", "Down"]', "outcomePrices": prices,
                        }
                        with self.assertRaises(ValidationError):
                            PolymarketMarket.model_validate(market)
                        parent["markets"] = [market]
                        server.enqueue(response([parent]))
                        with self.assertLogs(level="ERROR") as captured:
                            batch = await source.fetch(baseline.checkpoint)
                        self.assertEqual(batch.events, ())
                        self.assertFalse(batch.has_checkpoint)
                        self.assertIsNone(batch.checkpoint)
                        self.assertNotIn("private", "\n".join(captured.output))

    async def test_keeps_title_only_when_optional_details_exceed_event_size_cap(self) -> None:
        """Given a fitting core and large known detail; When fetched; Then omit the whole block."""
        parent = nomination_parent([nominee("1", "Outcome " + "x" * 500, ("0.4", "0.6"))])
        with https_server() as server:
            server.enqueue(response([{"id": parent["id"], "title": parent["title"]}]))
            async with polymarket_source(server) as source:
                baseline = await source.fetch(None)
            cap = len(baseline.events[0].model_dump_json().encode("utf-8"))
            server.enqueue(response([parent]))
            async with polymarket_source(server, PolymarketSettings(max_event_bytes=cap)) as source:
                batch = await source.fetch(None)
        self.assertEqual(batch.events[0].content, baseline.events[0].content)
        self.assertLessEqual(len(batch.events[0].model_dump_json().encode("utf-8")), cap)
