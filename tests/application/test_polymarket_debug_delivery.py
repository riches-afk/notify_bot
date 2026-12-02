import asyncio
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from relay_engine.application.polling import open_polling
from relay_engine.application.polymarket_factory import PolymarketTop10Factory
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.models import TextContent
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import DedupConfig
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polling_fixture import GatedScheduler, PollingFixture
from tests.application.ws_supervisor_fixture import StreamReports
from tests.sources.http_fixture import HttpResponse, https_server
from tests.sources.polymarket_fixture import event, response


class PolymarketDebugDeliveryTests(PollingFixture):
    async def test_delivers_each_observation_when_debug_is_enabled_across_restart(self) -> None:
        """Given identical lists; When polling and restarting; Then only debug sends every fetch."""
        original = self.parsed.config.model_dump(mode="json")
        self.registry.register("sources", "polymarket_top10", PolymarketTop10Factory())
        policies = (DedupConfig(), DedupConfig(mode="content_window", window_seconds=300))
        cases = product((False, True), (None, False, True), policies, (False, True))
        with TemporaryDirectory(prefix="polymarket-debug-") as directory:
            for index, (streaming, debug, dedup, empty) in enumerate(cases):
                with self.subTest(streaming=streaming, debug=debug, dedup=dedup, empty=empty):
                    self.path = Path(directory) / f"case-{index}.db"
                    self.settings = SqliteSettings(self.path)
                    clients_before = len(self.clients.clients)
                    signature = sha256(b"[]" if empty else b'["1"]').hexdigest()
                    text = "Polymarket · TOP 10\n\n" + (
                        "No active events available." if empty else "01 · Parent event "
                        "(https://polymarket.com/event/event-1)\nVol：12.5 · Mkts：0/0"
                    )
                    with https_server() as server:
                        def trusted_source(
                            settings: PolymarketSettings, *,
                            on_parse_fallback: Callable[[int], None] | None = None,
                            exclude_tag_ids: frozenset[str] = frozenset(),
                        ) -> PolymarketTop10Source:
                            return PolymarketTop10Source(
                                settings, endpoint=server.url + "/events",
                                on_parse_fallback=on_parse_fallback,
                                exclude_tag_ids=exclude_tag_ids,
                                client_factory=lambda: httpx.AsyncClient(
                                    verify=server.ssl_context, trust_env=False,
                                ),
                            )

                        self.parsed = parse_configuration(json.dumps({
                            **original, "sources": [{
                                "id": "feed", "plugin": "polymarket_top10",
                                "interval_seconds": 1,
                                "options": {} if debug is None else {"debug": debug},
                                "dedup": dedup.model_dump(mode="json"),
                            }],
                        }), self.registry, {"OUTPUT_URL": "placeholder"})
                        with patch(
                            "relay_engine.application.polymarket_factory.PolymarketTop10Source",
                            trusted_source,
                        ):
                            for cycle in range(2):
                                scheduler = GatedScheduler()
                                scope = (open_streaming(
                                    self.settings, parsed=self.parsed, secrets=self.secrets,
                                    reporter=self.reports, stream_reporter=StreamReports(),
                                    registry=self.registry, scheduler_factory=scheduler.factory,
                                    clock=lambda: 600_000,
                                ) if streaming else open_polling(
                                    self.settings, parsed=self.parsed, secrets=self.secrets,
                                    reporter=self.reports, registry=self.registry,
                                    scheduler_factory=scheduler.factory, clock=lambda: 600_000,
                                ))
                                async with scope as session:
                                    running = asyncio.create_task(session.run())
                                    try:
                                        await asyncio.wait_for(scheduler.started.wait(), 5)
                                        for tick in range(2):
                                            observation = cycle * 2 + tick + 1
                                            server.enqueue(response([] if empty else [event("1")]))
                                            await asyncio.wait_for(scheduler.jobs[0].operation(), 5)
                                            self.assertEqual(self.reports.items[-1].code, "poll_ok")
                                            self.assertEqual(
                                                await session.repository.get_checkpoint("feed"),
                                                {"version": 1,
                                                 "revision": observation if debug else 1,
                                                 "last_signature": signature},
                                            )
                                            if debug or observation == 1:
                                                request = await asyncio.wait_for(
                                                    self.clients.clients[-1].requests.get(), 5,
                                                )
                                                assert isinstance(request.content, TextContent)
                                                self.assertEqual(request.content.text, text)
                                                self.assertIsNotNone(request.content.presentation)
                                        baseline = await session.repository.get_checkpoint("feed")
                                        server.enqueue(HttpResponse(body=b"[invalid-json"))
                                        await asyncio.wait_for(scheduler.jobs[0].operation(), 5)
                                        self.assertEqual(self.reports.items[-1].code, "poll_failed")
                                        self.assertEqual(
                                            await session.repository.get_checkpoint("feed"),
                                            baseline,
                                        )
                                    finally:
                                        session.stop()
                                        await asyncio.wait_for(running, 5)
                                        await session.aclose()
                    self.assertEqual(
                        [len(client.sent) for client in self.clients.clients[clients_before:]],
                        [2, 2] if debug else [1, 0],
                    )
                    with closing(sqlite3.connect(self.path)) as connection:
                        rows = connection.execute(
                            "SELECT e.external_id, e.status, d.status, d.attempts "
                            "FROM incoming_events e JOIN deliveries d ON d.event_id=e.id",
                        ).fetchall()
                        self.assertCountEqual(rows, [
                            (f"polymarket-top10:v1:{revision}:{signature}",
                             "routed", "succeeded", 1)
                            for revision in range(1, 5 if debug else 2)
                        ])
                        self.assertEqual(connection.execute(
                            "SELECT count(*) FROM dead_letters",
                        ).fetchone(), (0,))
