import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from hashlib import sha256

import httpx

from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.domain.models import DeliveryRequest, InboundMessage, JsonValue, TextContent
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.dispatcher_fixture import dispatch_snapshot
from tests.application.polling_fixture import PollingFixture
from tests.sources.http_fixture import HttpResponse, HttpsServer, https_server
from tests.sources.polymarket_fixture import event, response
from tests.sources.polymarket_summary_fixture import binary_parent, quoted_market


@dataclass(frozen=True, slots=True)
class LoopbackFactory:
    server: HttpsServer
    options_schema: type[PolymarketTop10Options] = PolymarketTop10Options
    api_version: int = 1
    distribution_version: str = "test"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text"}))

    def create(self, config: PolymarketTop10Options) -> PolymarketTop10Source:
        return PolymarketTop10Source(
            PolymarketSettings(timeout_seconds=4), endpoint=self.server.url + "/events",
            client_factory=lambda: httpx.AsyncClient(
                verify=self.server.ssl_context, trust_env=False, follow_redirects=False, timeout=4,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            ),
        )


class PolymarketSummaryDeliveryTests(PollingFixture):
    def configure(self, server: HttpsServer) -> None:
        self.registry.register("sources", "polymarket_top10", LoopbackFactory(server))
        config = self.parsed.config.model_copy(update={
            "sources": (self.parsed.config.sources[0].model_copy(update={
                "plugin": "polymarket_top10",
            }),),
        })
        self.parsed = replace(self.parsed, config=config, snapshot=dispatch_snapshot(config))

    def assert_settled(self, request: DeliveryRequest, identity: str) -> None:
        self.assertEqual((request.route_id, request.target_id), ("forward", "destination"))
        with closing(sqlite3.connect(self.path)) as connection:
            row = connection.execute(
                "SELECT d.content_json, e.payload_json, e.external_id, e.route_config_hash, "
                "e.status, d.status, d.attempts FROM deliveries d "
                "JOIN incoming_events e ON e.id=d.event_id WHERE d.id=? AND e.id=?",
                (request.delivery_id, request.event_id),
            ).fetchone()
            assert row is not None
            self.assertEqual(TextContent.model_validate_json(row[0]), request.content)
            self.assertEqual(InboundMessage.model_validate_json(row[1]).content, request.content)
            self.assertEqual(row[2:], (
                identity, self.parsed.snapshot.config_hash, "routed", "succeeded", 1,
            ))
            self.assertEqual(connection.execute(
                "SELECT attempt_no, outcome, finished_at_ms IS NOT NULL FROM delivery_attempts",
            ).fetchall(), [(1, "success", 1)])
            self.assertEqual(connection.execute(
                "SELECT (SELECT count(*) FROM incoming_events), "
                "(SELECT count(*) FROM deliveries), (SELECT count(*) FROM dead_letters)",
            ).fetchone(), (1, 1, 0))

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
        fallback = f"1. {parent['title']}"
        self.assertIn(fallback, request.content.text)
        self.assertIn("2. Signal arrival", request.content.text)
        section = request.content.text.split(fallback, 1)[1].split("2. Signal arrival", 1)[0]
        if detail is None:
            self.assertEqual(section.strip(), "")
        else:
            self.assertIn(detail, section)
            self.assertEqual(section.count("%"), 1)
        self.assertNotIn("canary", request.content.text)
        healthy = request.content.text.split("2. Signal arrival", 1)[1]
        self.assertIn("Will the signal arrive? (market-implied probabilities):\n  Yes: 25.50%",
                      healthy)
        self.assertEqual(healthy.count("%"), 1)

    async def test_delivers_summary_when_optional_outcomes_json_is_malformed(self) -> None:
        """Given bad outcomes and a healthy child; When polling; Then persist recovered detail."""
        parent: dict[str, JsonValue] = {**binary_parent(), "id": "bad-outcomes", "markets": [
            {**quoted_market("bad"), "outcomes": "optional-detail-canary{"}, quoted_market(),
        ]}
        await self.assert_summary_delivered(parent, "Yes: 25.50%")

    async def test_delivers_summary_when_optional_prices_json_is_malformed(self) -> None:
        """Given malformed prices; When polling HTTPS; Then commit and deliver the whole digest."""
        parent: dict[str, JsonValue] = {**binary_parent(), "id": "bad-prices", "markets": [
            {**quoted_market("bad"), "outcomePrices": "optional-price-canary{"}, quoted_market(),
        ]}
        await self.assert_summary_delivered(parent, "Yes: 25.50%")

    async def test_delivers_summary_when_optional_detail_has_wrong_type(self) -> None:
        """Given a malformed child question; When polling; Then deliver its healthy sibling."""
        parent: dict[str, JsonValue] = {**binary_parent(), "id": "bad-type", "markets": [
            {**quoted_market("bad"), "question": 42}, quoted_market(),
        ]}
        await self.assert_summary_delivered(parent, "Yes: 25.50%")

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
            parent, "Which signal arrives? (market-implied probabilities):\n  Light: 70.00%",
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
