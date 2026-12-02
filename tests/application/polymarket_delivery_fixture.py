"""Real loopback Source composition and durable summary settlement assertions."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace

import httpx

from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.domain.models import DeliveryRequest, InboundMessage, TextContent
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.dispatcher_fixture import dispatch_snapshot
from tests.application.polling_fixture import PollingFixture
from tests.sources.http_fixture import HttpsServer


@dataclass(frozen=True, slots=True)
class LoopbackFactory:
    server: HttpsServer
    options_schema: type[PolymarketTop10Options] = PolymarketTop10Options
    api_version: int = 1
    distribution_version: str = "test"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text"}))

    def create(self, config: PolymarketTop10Options) -> PolymarketTop10Source:
        return PolymarketTop10Source(
            PolymarketSettings(timeout_seconds=4, top_n=config.top_n),
            endpoint=self.server.url + "/events",
            exclude_tag_ids=frozenset(config.exclude_tag_ids),
            client_factory=lambda: httpx.AsyncClient(
                verify=self.server.ssl_context, trust_env=False, follow_redirects=False, timeout=4,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            ),
        )


class PolymarketDeliveryFixture(PollingFixture):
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
