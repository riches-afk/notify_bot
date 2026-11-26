import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Final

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

_WINNER_RULES: Final = (
    'In the upcoming NFL football game between Steelers and Bengals, '
    'scheduled for November 15 at 8:20PM ET:\n'
    'This market will resolve to "Steelers" if Steelers win the game.\n'
    'This market will resolve to "Bengals" if Bengals win the game.\n'
    'Overtime is included if played.\n'
    'If the game ends in a tie, this market will resolve 50-50.\n'
    'If the game is postponed, this market will remain open until the game has been completed.\n'
    'If the game is canceled entirely, with no make-up game, this market will resolve 50-50.'
)


def winner_market() -> dict[str, JsonValue]:
    return {
        "id": "6248161", "question": "Steelers vs. Bengals", "description": _WINNER_RULES,
        "slug": "nfl-pit-cin-2026-11-16", "sportsMarketType": "moneyline",
        "active": True, "closed": False, "archived": False, "acceptingOrders": True,
        "outcomes": '["Steelers", "Bengals"]', "outcomePrices": '["0.255", "0.745"]',
    }


def healthy_parent() -> dict[str, JsonValue]:
    return {
        "id": "1258853", "title": "Steelers vs. Bengals", "description": _WINNER_RULES,
        "slug": "nfl-pit-cin-2026-11-16", "ticker": "nfl-pit-cin-2026-11-16",
        "active": True, "closed": False, "archived": False, "volume24hr": 2788217.7299740007,
        "markets": [winner_market(), {
            **winner_market(), "id": "6305290", "question": "Spread: Steelers (-1.5)",
            "sportsMarketType": "spreads", "groupItemTitle": "Spread -1.5",
            "slug": "nfl-pit-cin-2026-11-16-spread-away-1pt5",
            "description": 'This market resolves to Steelers if they win by 2 or more points.',
            "outcomePrices": '["0.225", "0.775"]',
        }],
    }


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
            exclude_tag_ids=frozenset(config.exclude_tag_ids),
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

    async def assert_fallback_delivered(self, parent: dict[str, JsonValue]) -> None:
        signature = sha256(json.dumps(
            [parent["id"], "1258853"], separators=(",", ":"),
        ).encode()).hexdigest()
        with https_server() as server:
            self.configure(server)
            server.enqueue(response([parent, healthy_parent()]))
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
        self.assertIn("2. Steelers vs. Bengals", request.content.text)
        section = request.content.text.split(fallback, 1)[1].split("2. Steelers vs. Bengals", 1)[0]
        self.assertEqual(section.strip(), "", "fallback must contain only rank and parent title")
        healthy = request.content.text.split("2. Steelers vs. Bengals", 1)[1]
        self.assertRegex(healthy, r"Steelers[^\n]*25\.5(?:0)?%")
        self.assertRegex(healthy, r"Bengals[^\n]*74\.5(?:0)?%")
        self.assertNotIn("Spread", healthy)
        self.assertNotIn("22.50%", healthy)

    async def test_delivers_summary_when_optional_outcomes_json_is_malformed(self) -> None:
        """Given one bad child; When polling HTTPS; Then deliver fallback and healthy details."""
        parent: dict[str, JsonValue] = {**healthy_parent(), "id": "bad-outcomes", "markets": [
            {**winner_market(), "outcomes": "optional-detail-canary{"},
        ]}
        await self.assert_fallback_delivered(parent)

    async def test_delivers_summary_when_optional_prices_json_is_malformed(self) -> None:
        """Given malformed prices; When polling HTTPS; Then commit and deliver the whole digest."""
        parent: dict[str, JsonValue] = {**healthy_parent(), "id": "bad-prices", "markets": [
            {**winner_market(), "outcomePrices": "optional-price-canary{"},
        ]}
        await self.assert_fallback_delivered(parent)

    async def test_delivers_summary_when_optional_detail_has_wrong_type(self) -> None:
        """Given a non-string child question; When polling; Then degrade only that parent."""
        parent: dict[str, JsonValue] = {**healthy_parent(), "id": "bad-type", "markets": [
            {**winner_market(), "question": 42},
        ]}
        await self.assert_fallback_delivered(parent)

    async def test_delivers_summary_when_parent_classification_is_unknown(self) -> None:
        """Given no verified classification; When polling; Then omit all unverified details."""
        parent: dict[str, JsonValue] = {**event("unknown", "Unclassified parent"), "markets": [{
            "id": "unknown-child", "question": "unclassified-child-canary", "closed": False,
            "outcomes": '["Yes", "No"]', "outcomePrices": '["0.6", "0.4"]',
        }]}
        await self.assert_fallback_delivered(parent)

    async def test_delivers_summary_when_parent_has_ambiguous_main_winner(self) -> None:
        """Given two main-winner candidates; When polling; Then never choose one arbitrarily."""
        parent: dict[str, JsonValue] = {**healthy_parent(), "id": "ambiguous", "markets": [
            winner_market(), {**winner_market(), "id": "duplicate-main"},
        ]}
        await self.assert_fallback_delivered(parent)

    async def test_preserves_delivered_baseline_when_core_wire_data_is_invalid(self) -> None:
        """Given a delivered baseline; When core JSON/ID/title fail; Then retain it without DLQ."""
        signature = sha256(b'["1258853"]').hexdigest()
        with https_server() as server:
            self.configure(server)
            async with self.scope() as session:
                running = await self.start(session)
                try:
                    server.enqueue(response([healthy_parent()]))
                    await asyncio.wait_for(self.scheduler.jobs[0].operation(), 5)
                    baseline = await session.repository.get_checkpoint("feed")
                    self.assertEqual(baseline, {
                        "version": 1, "revision": 1, "last_signature": signature,
                    })
                    request = await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)
                    invalid = (
                        HttpResponse(body=b"[invalid-json"),
                        response([{**healthy_parent(), "id": 42}]),
                        response([{**healthy_parent(), "id": "new", "title": "  "}]),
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
