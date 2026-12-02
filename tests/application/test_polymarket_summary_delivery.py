import asyncio
import json
from hashlib import sha256
from unittest.mock import patch

from relay_engine.domain.models import JsonValue, SourceBatch, TextContent
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polymarket_delivery_fixture import LoopbackFactory as LoopbackFactory
from tests.application.polymarket_delivery_fixture import PolymarketDeliveryFixture
from tests.sources.http_fixture import HttpResponse, https_server
from tests.sources.polymarket_fixture import event, response
from tests.sources.polymarket_mixed_fixture import MIXED_NOW, MIXED_TEXT, mixed_page
from tests.sources.polymarket_summary_fixture import (
    assert_rich_content,
    binary_parent,
    quoted_market,
)


class PolymarketSummaryDeliveryTests(PolymarketDeliveryFixture):
    async def test_delivers_exact_source_text_when_ten_parents_cover_all_five_kinds(self) -> None:
        """Given mixed recovered details; When the pipeline runs; Then settle identical text."""
        parents = mixed_page()
        signature = sha256(json.dumps(
            [parent["id"] for parent in parents], separators=(",", ":"),
        ).encode()).hexdigest()
        batches: list[SourceBatch] = []
        fetch = PolymarketTop10Source.fetch

        async def capture(source: PolymarketTop10Source, checkpoint: JsonValue) -> SourceBatch:
            batch = await fetch(source, checkpoint)
            batches.append(batch)
            return batch

        with (https_server() as server,
              patch("relay_engine.sources.polymarket_top10.datetime") as clock,
              patch.object(PolymarketTop10Source, "fetch", capture),
              self.assertLogs("relay_engine.sources.polymarket_top10", level="ERROR") as logs):
            clock.now.return_value = MIXED_NOW
            self.configure(server)
            server.enqueue(response(parents))
            async with self.scope() as session:
                running = await self.start(session)
                try:
                    await asyncio.wait_for(self.scheduler.jobs[0].operation(), 5)
                    checkpoint = await session.repository.get_checkpoint("feed")
                    request = await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)
                finally:
                    session.stop()
                    await asyncio.wait_for(running, 5)
                    await session.aclose()
            self.assertEqual(server.records.qsize(), 1)
        self.assertEqual(checkpoint, {
            "version": 1, "revision": 1, "last_signature": signature,
        })
        self.assertEqual(len(batches), 1)
        source_event, = batches[0].events
        assert_rich_content(source_event.content, MIXED_TEXT)
        self.assertEqual(request.content, source_event.content)
        self.assertEqual(self.clients.clients[0].sent, [request])
        self.assertEqual([record.getMessage() for record in logs.records], [
            "optional_details_invalid parent_ordinal=5",
        ])
        self.assertIsNone(logs.records[0].exc_info)
        self.assertEqual(self.reports.items[-1].code, "poll_ok")
        self.assert_settled(request, f"polymarket-top10:v1:1:{signature}")

    async def assert_summary_delivered(
        self, parent: dict[str, JsonValue], detail: str | None,
    ) -> None:
        signature = sha256(json.dumps(
            [parent["id"], "binary"], separators=(",", ":"),
        ).encode()).hexdigest()
        with https_server() as server:
            self.configure(server)
            server.enqueue(response([parent, binary_parent()]))
            async with self.scope() as session:
                running = await self.start(session)
                try:
                    await asyncio.wait_for(self.scheduler.jobs[0].operation(), 5)
                    self.assertEqual(await session.repository.get_checkpoint("feed"), {
                        "version": 1, "revision": 1, "last_signature": signature,
                    }, "optional parent details must not fail the entire poll")
                    request = await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)
                    self.assertEqual(self.reports.items[-1].code, "poll_ok")
                finally:
                    session.stop()
                    await asyncio.wait_for(running, 5)
                    await session.aclose()
            self.assertEqual(server.records.get_nowait().path, "/events")
            self.assertTrue(server.records.empty())
        self.assert_settled(request, f"polymarket-top10:v1:1:{signature}")
        assert isinstance(request.content, TextContent)
        fallback = f"01 · {parent['title']}"
        self.assertIn(fallback, request.content.text)
        self.assertIn("02 · Signal arrival", request.content.text)
        section = request.content.text.split(fallback, 1)[1].split("02 · Signal arrival", 1)[0]
        if detail is None:
            self.assertEqual(section.strip(),
                             "(https://polymarket.com/event/event-unknown)\nVol：12.5 · Mkts：0/1")
        else:
            self.assertIn(detail, section)
            self.assertEqual(section.count("%"), 1)
        self.assertNotIn("canary", request.content.text)
        healthy = request.content.text.split("02 · Signal arrival", 1)[1]
        self.assertIn("- Will the signal arrive? — 25.50%",
                      healthy)
        self.assertEqual(healthy.count("%"), 1)

    async def test_delivers_summary_when_optional_outcomes_json_is_malformed(self) -> None:
        """Given bad outcomes and a healthy child; When polling; Then persist recovered detail."""
        parent: dict[str, JsonValue] = {**binary_parent(), "id": "bad-outcomes", "markets": [
            {**quoted_market("bad"), "outcomes": "optional-detail-canary{"}, quoted_market(),
        ]}
        await self.assert_summary_delivered(parent, "— 25.50%")

    async def test_delivers_summary_when_optional_prices_json_is_malformed(self) -> None:
        """Given malformed prices; When polling HTTPS; Then commit and deliver the whole digest."""
        parent: dict[str, JsonValue] = {**binary_parent(), "id": "bad-prices", "markets": [
            {**quoted_market("bad"), "outcomePrices": "optional-price-canary{"}, quoted_market(),
        ]}
        await self.assert_summary_delivered(parent, "— 25.50%")

    async def test_delivers_summary_when_optional_detail_has_wrong_type(self) -> None:
        """Given a malformed child question; When polling; Then deliver its healthy sibling."""
        parent: dict[str, JsonValue] = {**binary_parent(), "id": "bad-type", "markets": [
            {**quoted_market("bad"), "question": 42}, quoted_market(),
        ]}
        await self.assert_summary_delivered(parent, "— 25.50%")

    async def test_delivers_summary_when_parent_classification_is_unknown(self) -> None:
        """Given missing strict status flags; When polling; Then omit unavailable detail."""
        parent: dict[str, JsonValue] = {**event("unknown", "Unclassified parent"), "markets": [{
            "id": "unknown-child", "question": "unclassified-child-canary", "closed": False,
            "outcomes": '["Yes", "No"]', "outcomePrices": '["0.6", "0.4"]',
        }]}
        await self.assert_summary_delivered(parent, None)

    async def test_delivers_unknown_summary_when_duplicate_ids_exclude_siblings(self) -> None:
        """Given duplicate IDs; When polling; Then deliver the surviving nonbinary quote."""
        parent: dict[str, JsonValue] = {**binary_parent(), "id": "duplicate", "markets": [
            quoted_market(), quoted_market(),
            {**quoted_market("survivor", "Which signal arrives?"),
             "outcomes": ["Light", "Sound"], "outcomePrices": ["0.7", "0.3"]},
        ]}
        await self.assert_summary_delivered(
            parent, "- Which signal arrives? — Light 70.00%",
        )

    async def test_preserves_delivered_baseline_when_core_wire_data_is_invalid(self) -> None:
        """Given a delivered baseline; When core JSON/ID/title fail; Then retain it without DLQ."""
        signature = sha256(b'["binary"]').hexdigest()
        with https_server() as server:
            self.configure(server)
            async with self.scope() as session:
                running = await self.start(session)
                try:
                    server.enqueue(response([binary_parent()]))
                    await asyncio.wait_for(self.scheduler.jobs[0].operation(), 5)
                    baseline = await session.repository.get_checkpoint("feed")
                    self.assertEqual(baseline, {
                        "version": 1, "revision": 1, "last_signature": signature,
                    })
                    request = await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)
                    invalid = (
                        HttpResponse(body=b"[invalid-json"),
                        response([{**binary_parent(), "id": 42}]),
                        response([{**binary_parent(), "id": "new", "title": "  "}]),
                    )
                    for wire in invalid:
                        with self.subTest(body=wire.body[:40]):
                            server.enqueue(wire)
                            await asyncio.wait_for(self.scheduler.jobs[0].operation(), 5)
                            self.assertEqual(self.reports.items[-1].code, "poll_failed")
                            self.assertEqual(await session.repository.get_checkpoint("feed"),
                                             baseline)
                            self.assertFalse(running.done())
                finally:
                    session.stop()
                    await asyncio.wait_for(running, 5)
                    await session.aclose()
        self.assertEqual(self.clients.clients[0].sent, [request])
        self.assert_settled(request, f"polymarket-top10:v1:1:{signature}")
