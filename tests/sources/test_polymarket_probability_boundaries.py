import json
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import JsonValue, TextContent
from relay_engine.domain.polymarket import PolymarketSettings
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import binary_parent, quoted_market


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
            "[]", '["0.5"]', '["0.2", "0.3", "0.4"]', {}, 1, True,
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
                        parent["markets"] = [market]
                        server.enqueue(response([parent]))
                        with self.assertLogs(level="ERROR") as captured:
                            batch = await source.fetch(baseline.checkpoint)
                        self.assertEqual(batch.events, ())
                        self.assertFalse(batch.has_checkpoint)
                        self.assertIsNone(batch.checkpoint)
                        self.assertNotIn("private", "\n".join(captured.output))

    async def test_keeps_title_only_when_optional_details_exceed_event_size_cap(self) -> None:
        """Given oversized unknown detail; When fetched; Then omit the whole block."""
        parent: dict[str, JsonValue] = {**binary_parent(), "markets": [
            {**quoted_market(question="Which outcome " + "x" * 500), "outcomes": ["Up", "Down"]},
        ]}
        with https_server() as server:
            server.enqueue(response([{"id": parent["id"], "title": parent["title"],
                                      "slug": parent["slug"]}]))
            async with polymarket_source(server) as source:
                baseline = await source.fetch(None)
            cap = len(baseline.events[0].model_dump_json().encode("utf-8"))
            server.enqueue(response([parent]))
            async with polymarket_source(server, PolymarketSettings(max_event_bytes=cap)) as source:
                batch = await source.fetch(None)
        content = batch.events[0].content
        assert isinstance(content, TextContent) and content.presentation is not None
        self.assertEqual(content.text, "Polymarket · TOP 10\n\n01 · Signal arrival "
                                     "(https://polymarket.com/event/signal-arrival)")
        self.assertLessEqual(len(batch.events[0].model_dump_json().encode("utf-8")), cap)
