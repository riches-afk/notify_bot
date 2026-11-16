import hashlib
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from tests.sources.http_fixture import HttpResponse, https_server
from tests.sources.polymarket_fixture import event, polymarket_source, response
from tests.sources.polymarket_summary_fixture import (
    WireObject,
    digest_text,
    moneyline,
    sports_parent,
)


class PolymarketSummaryFallbackTests(IsolatedAsyncioTestCase):
    async def test_keeps_only_rank_and_title_when_parent_type_is_unknown(self) -> None:
        """Given valid optional data without type evidence; When fetched; Then retain only core."""
        parent = event("unknown", "Unclassified forecast")
        parent["markets"] = [{
            "closed": False, "active": True, "archived": False, "acceptingOrders": True,
            "question": "Unverified child?", "outcomes": '["Yes", "No"]',
            "outcomePrices": '["0.65", "0.35"]',
        }]
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).splitlines()[1:], ["1. Unclassified forecast"])

    async def test_keeps_healthy_sibling_when_one_parent_has_a_malformed_child(self) -> None:
        """Given bad child data beside a verified game; When fetched; Then deliver both cores."""
        broken: WireObject = {
            **sports_parent(), "id": "broken", "title": "Safe parent title",
            "markets": [moneyline(), {**moneyline(), "outcomePrices": "private-bad-quotes"}],
        }
        with https_server() as server:
            server.enqueue(response([broken, sports_parent()]))
            async with polymarket_source(server) as source:
                batch = await source.fetch(None)
        broken_text, healthy = digest_text(batch).split("2. Steelers vs. Bengals", 1)
        self.assertEqual(broken_text.splitlines()[1:], ["1. Safe parent title"])
        self.assertRegex(healthy, r"Steelers[^\w\n]*25\.50%")
        self.assertRegex(healthy, r"Bengals[^\w\n]*74\.50%")
        self.assertEqual(healthy.count("%"), 2)
        self.assertNotRegex(healthy, r"1H Moneyline|1Q Moneyline|Spread:")

    async def test_falls_back_per_parent_when_optional_fields_are_malformed(self) -> None:
        """Given invalid optional wire shapes; When fetched; Then report ERROR and keep core."""
        invalid: tuple[dict[str, JsonValue], ...] = (
            {"markets": {}}, {"markets": "private-markets"}, {"markets": [None]},
            {"markets": [12]}, {"markets": [[]]},
            {"volume24hr": "private-volume"}, {"volume24hr": True}, {"volume24hr": -1},
            {"slug": "../private-slug"}, {"slug": []}, {"slug": ""},
            {"electionType": []}, {"negRisk": "private-flag"},
            {"sport": "private-sport"}, {"sport": {"sport": []}},
        )
        child_errors: tuple[dict[str, JsonValue], ...] = (
            {"outcomes": "private-not-json"}, {"outcomes": ["Yes", "No"]},
            {"outcomes": '["", "No"]'}, {"outcomes": '[true, "No"]'},
            {"outcomes": '["Yes"]'}, {"outcomes": "{}"},
            {"outcomePrices": "private-not-json"}, {"outcomePrices": [0.3, 0.7]},
            {"outcomePrices": '["0.3"]'}, {"outcomePrices": '["-0.001", "0.9"]'},
            {"outcomePrices": '["1.001", "0.1"]'},
            {"outcomePrices": '["NaN", "0.1"]'}, {"outcomePrices": '[true, "0.1"]'},
            {"question": []}, {"groupItemTitle": 42}, {"description": {}},
            {"closed": "false"}, {"active": 1}, {"archived": "false"},
            {"acceptingOrders": "true"}, {"sportsMarketType": []},
            {"negRiskMarketID": []},
        )
        invalid += tuple({"markets": [{**moneyline(), **fields}]} for fields in child_errors)
        with https_server() as server:
            async with polymarket_source(server) as source:
                for index, fields in enumerate(invalid):
                    with self.subTest(case=index):
                        parent = {**sports_parent(), "title": "Safe core", **fields}
                        server.enqueue(response([parent]))
                        with self.assertLogs(level="ERROR"):
                            batch = await source.fetch(None)
                        self.assertEqual(digest_text(batch).splitlines()[1:], ["1. Safe core"])

    async def test_logs_safely_when_optional_detail_parsing_fails(self) -> None:
        """Given distinct core and private canaries; When fetched; Then ERROR leaks no payload."""
        canary = "synthetic-private-detail-canary"
        private_url = "https://private.example.invalid/" + canary
        parent: WireObject = {
            **sports_parent(), "title": "Safe public parent",
            "markets": [{**moneyline(), "outcomes": canary, "question": private_url}],
        }
        with https_server() as server:
            server.enqueue(response([parent]))
            async with polymarket_source(server) as source:
                with self.assertLogs(level="ERROR") as captured:
                    batch = await source.fetch(None)
        self.assertEqual(digest_text(batch).splitlines()[1:], ["1. Safe public parent"])
        output = "\n".join(captured.output)
        for private in (canary, private_url, server.url, "Safe public parent"):
            self.assertNotIn(private, output)
        self.assertTrue(all(record.exc_info is None for record in captured.records))

    async def test_logs_without_emitting_when_bad_details_have_unchanged_parent_ids(self) -> None:
        """Given a v1 baseline and bad details; When IDs match; Then report but not advance."""
        signature = hashlib.sha256(b'["1258853"]').hexdigest()
        checkpoint: dict[str, JsonValue] = {
            "version": 1, "last_signature": signature, "revision": 7,
        }
        parent: WireObject = {
            **sports_parent(),
            "markets": [{**moneyline(), "outcomePrices": "private-unchanged-canary"}],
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
                        self.assertEqual(digest_text(batch).splitlines()[1:], ["1. Event missing"])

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
                        parent: WireObject = {**sports_parent(), "markets": [False], **fields}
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

    async def test_rejects_page_when_core_ids_repeat_or_parent_count_exceeds_ten(self) -> None:
        """Given duplicate IDs or eleven parents; When fetched; Then core page limits stay fatal."""
        pages = (
            [sports_parent(), sports_parent()],
            [event(str(index)) for index in range(11)],
        )
        with https_server() as server:
            async with polymarket_source(server) as source:
                for parents in pages:
                    with self.subTest(count=len(parents)):
                        server.enqueue(response(parents))
                        with self.assertRaises(SourceError) as raised:
                            await source.fetch(None)
                        self.assertEqual(raised.exception.code, "mapping")
