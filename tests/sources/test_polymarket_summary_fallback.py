import hashlib
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from tests.sources.http_fixture import HttpResponse, https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    binary_parent,
    digest_text,
    quoted_market,
)


class PolymarketSummaryFallbackTests(IsolatedAsyncioTestCase):
    async def test_keeps_only_rank_and_title_when_no_unknown_candidate_is_displayable(self) -> None:
        """Given an unnamed nonbinary market; When fetched; Then retain only the core."""
        parent = event("unknown", "Unclassified forecast")
        parent["markets"] = [{
            "closed": False, "active": True, "archived": False, "acceptingOrders": True,
            "question": None, "outcomes": '["Up", "Down"]',
            "outcomePrices": '["0.65", "0.35"]',
        }]
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).split("\n\n")[1:], [
            "01 · Unclassified forecast (https://polymarket.com/event/event-unknown)\n"
            "Vol：12.5 · Mkts：0/1",
        ])

    async def test_keeps_healthy_sibling_when_one_parent_has_a_malformed_child(self) -> None:
        """Given two child defects; When fetched; Then recover with one original ordinal report."""
        broken: WireObject = {
            **binary_parent(), "id": "broken", "title": "Safe parent title",
            "markets": [False, {**quoted_market(), "groupItemTitle": "Recovered"},
                        {**quoted_market("bad"), "outcomePrices": "private-bad-quotes"}],
        }
        with https_server() as server:
            server.enqueue(response([event("empty"), broken, binary_parent()]))
            async with polymarket_source(server) as source:
                with self.assertLogs(level="ERROR") as captured:
                    batch = await source.fetch(None)
        broken_text, healthy = digest_text(batch).split("03 · Signal arrival", 1)
        self.assertIn("02 · Safe parent title", broken_text)
        self.assertIn("Mkts：1/3", broken_text)
        self.assertIn("- Will the signal arrive? — 25.50%",
                      broken_text)
        self.assertIn("— 25.50%", healthy)
        self.assertEqual(len(captured.records), 1)
        self.assertIn("parent_ordinal=2", captured.output[0])

    async def test_falls_back_per_parent_when_optional_fields_are_malformed(self) -> None:
        """Given invalid optional wire shapes; When fetched; Then report ERROR and keep core."""
        invalid: tuple[dict[str, JsonValue], ...] = (
            {"markets": {}}, {"markets": "private-markets"}, {"markets": [None]},
            {"markets": [12]}, {"markets": [[]]},
            {"volume24hr": "private-volume"}, {"volume24hr": True}, {"volume24hr": -1},
            {"slug": "../private-slug"}, {"slug": []}, {"slug": ""},
            {"negRisk": "private-flag"}, {"description": []},
            {"active": "true"}, {"closed": 1}, {"archived": "false"},
            {"negRiskMarketID": []},
        )
        child_errors: tuple[dict[str, JsonValue], ...] = (
            {"outcomes": "private-not-json"},
            {"outcomes": '["", "No"]'}, {"outcomes": '[true, "No"]'},
            {"outcomes": '["Yes"]'}, {"outcomes": "{}"},
            {"outcomePrices": "private-not-json"},
            {"outcomePrices": '["0.3"]'}, {"outcomePrices": '["-0.001", "0.9"]'},
            {"outcomePrices": '["1.001", "0.1"]'},
            {"outcomePrices": '["NaN", "0.1"]'}, {"outcomePrices": '[true, "0.1"]'},
            {"question": []}, {"groupItemTitle": 42}, {"description": {}},
            {"closed": "false"}, {"active": 1}, {"archived": "false"},
            {"acceptingOrders": "true"},
            {"negRiskMarketID": []},
        )
        invalid += tuple({"markets": [{**quoted_market(), **fields}]} for fields in child_errors)
        with https_server() as server:
            async with polymarket_source(server) as source:
                for index, fields in enumerate(invalid):
                    with self.subTest(case=index):
                        parent = {**binary_parent(), "title": "Safe core", **fields}
                        server.enqueue(response([parent]))
                        with self.assertLogs(level="ERROR"):
                            batch = await source.fetch(None)
                        header_invalid = index < len(invalid) - len(child_errors) and index not in (
                            2, 3, 4,
                        )
                        expected = "01 · Safe core"
                        if not header_invalid:
                            total = 1
                            expected += (" (https://polymarket.com/event/signal-arrival)\n"
                                         f"Vol：120.5 · Mkts：0/{total}")
                        self.assertEqual(digest_text(batch).split("\n\n")[1:], [expected])

    async def test_logs_safely_when_optional_detail_parsing_fails(self) -> None:
        """Given distinct core and private canaries; When fetched; Then ERROR leaks no payload."""
        canary = "synthetic-private-detail-canary"
        private_url = "https://private.example.invalid/" + canary
        parent: WireObject = {
            **binary_parent(), "title": "Safe public parent",
            "markets": [{**quoted_market(), "outcomes": canary, "question": private_url}],
        }
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                with self.assertLogs(level="ERROR") as captured:
                    batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).split("\n\n")[1:], [
            "01 · Safe public parent (https://polymarket.com/event/signal-arrival)\n"
            "Vol：120.5 · Mkts：0/1",
        ])
        output = "\n".join(captured.output)
        for private in (canary, private_url, server.url, "Safe public parent"):
            self.assertNotIn(private, output)
        self.assertTrue(all(record.exc_info is None for record in captured.records))

    async def test_logs_without_emitting_when_bad_details_have_unchanged_parent_ids(self) -> None:
        """Given a v1 baseline and bad details; When IDs match; Then report but not advance."""
        signature = hashlib.sha256(b'["binary"]').hexdigest()
        checkpoint: dict[str, JsonValue] = {
            "version": 1, "last_signature": signature, "revision": 7,
        }
        parent: WireObject = {
            **binary_parent(),
            "markets": [quoted_market(),
                        {**quoted_market("broken"), "outcomePrices": "private-unchanged-canary"}],
        }
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                with self.assertLogs(level="ERROR") as captured:
                    batch = await source.fetch(checkpoint)
        self.assertEqual(batch.events, ())
        self.assertFalse(batch.has_checkpoint)
        self.assertIsNone(batch.checkpoint)
        self.assertEqual(checkpoint, {
            "version": 1, "last_signature": signature, "revision": 7,
        })
        self.assertNotIn("private-unchanged-canary", "\n".join(captured.output))

    async def test_uses_event_id_title_when_core_title_is_missing_or_null(self) -> None:
        """Given an unclassified parent without a title; When fetched; Then retain Event ID core."""
        with https_server() as server:
            async with polymarket_source(server) as source:
                for fields in ({}, {"title": None}):
                    with self.subTest(fields=fields):
                        parent = {**event("missing"), **fields}
                        if not fields:
                            parent.pop("title")
                        server.enqueue(response([parent]))
                        batch = await source.fetch(None)
                        self.assertEqual(digest_text(batch).split("\n\n")[1:], [
                            "01 · Event missing (https://polymarket.com/event/event-missing)\n"
                            "Vol：12.5 · Mkts：0/0",
                        ])

    async def test_rejects_page_when_core_is_invalid_even_with_bad_optional_details(self) -> None:
        """Given invalid core and malformed children; When fetched; Then never mask core errors."""
        invalid: tuple[dict[str, JsonValue], ...] = (
            {"id": ""}, {"id": " "}, {"id": 12}, {"id": True}, {"id": None},
            {"title": " "}, {"title": 12}, {"title": []}, {"title": True},
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for fields in invalid:
                    with self.subTest(fields=fields):
                        parent: WireObject = {**binary_parent(), "markets": [False], **fields}
                        server.enqueue(response([parent, event("healthy")]))
                        with self.assertRaises(SourceError) as raised:
                            await source.fetch(None)
                        self.assertEqual(raised.exception.code, "mapping")

    async def test_rejects_whole_page_when_json_or_top_level_shape_is_invalid(self) -> None:
        """Given invalid document syntax or shape; When fetched; Then do not emit partial data."""
        with https_server() as server:
            async with polymarket_source(server) as source:
                for body, code in (
                    (b"private-invalid-json", "decode"), (b"\xff", "decode"),
                    (b'{"id":"1"}', "mapping"), (b"[null]", "mapping"),
                    (b"[{}]", "mapping"),
                ):
                    with self.subTest(body=body):
                        server.enqueue(HttpResponse(body=body))
                        with self.assertRaises(SourceError) as raised:
                            await source.fetch(None)
                        self.assertEqual(raised.exception.code, code)

    async def test_rejects_page_when_ids_repeat_or_count_exceeds_configured_top_n(self) -> None:
        # Given duplicates or one parent beyond the configured response limit.
        with https_server() as server:
            for top_n in (10, 20, 100):
                for duplicate in (False, True):
                    with self.subTest(top_n=top_n, duplicate=duplicate):
                        parents = [event(str(index)) for index in range(top_n + (not duplicate))]
                        if duplicate:
                            parents[-1] = event("0", "Different title on duplicate ID")
                        async with polymarket_source(
                            server, PolymarketSettings(top_n=top_n),
                        ) as source:
                            server.enqueue(response(parents))
                            # When the actual source validates the complete response.
                            with self.assertRaises(SourceError) as raised:
                                await source.fetch(None)
                        # Then reject the page without slicing, deduplicating or emitting.
                        self.assertEqual(raised.exception.code, "mapping")
