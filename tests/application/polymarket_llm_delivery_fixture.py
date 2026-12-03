import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.application.polling import open_polling
from relay_engine.application.polling_session import PollingSession
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.models import DeliveryRequest, InboundMessage, TextContent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.config import ParsedConfiguration, parse_configuration
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.dispatcher_fixture import DispatchFactory, UnusedSecrets
from tests.application.polling_fixture import GatedScheduler, Reports
from tests.application.polymarket_llm_delivery_data import COMPACT_REPLY
from tests.application.ws_supervisor_fixture import StreamReports
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_summary_fixture import assert_rich_content


class PolymarketLlmDeliveryFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from relay_engine.contracts.llm import LlmService
        from relay_engine.domain.llm import LlmError, LlmReply

        class BorrowedService(LlmService):
            def __init__(self) -> None:
                self.calls: list[tuple[str, str | None, str | None]] = []
                self.text = COMPACT_REPLY
                self.texts: list[str] = []
                self.complete_reply = True
                self.finish_reason: Literal["stop", "length"] = "stop"
                self.error: LlmError | RuntimeError | TimeoutError | SourceError | None = None
                self.blocked = False
                self.entered = asyncio.Event()
                self.cancelled = asyncio.Event()
                self.release = asyncio.Event()
                self.finished = asyncio.Event()

            async def complete(
                self, prompt: str, *, system: str | None = None, node: str | None = None,
            ) -> LlmReply:
                self.calls.append((prompt, system, node))
                self.entered.set()
                try:
                    if self.blocked:
                        try:
                            await self.release.wait()
                        except asyncio.CancelledError:
                            self.cancelled.set()
                            await self.release.wait()
                            raise
                    if self.error is not None:
                        raise self.error
                    assert node is not None
                    return LlmReply(
                        text=self.texts.pop(0) if self.texts else self.text,
                        node=node, model="private-model-canary",
                        response_id="private-response-canary", finish_reason=self.finish_reason,
                        complete=self.complete_reply, usage=None,
                    )
                finally:
                    self.finished.set()

        self.service = BorrowedService()
        directory = self.enterContext(TemporaryDirectory(
            prefix="polymarket-delivery-",
        ))
        self.root = Path(directory)
        self.path = self.root / "inbox.db"
        self.settings = SqliteSettings(self.path)
        self.server = self.enterContext(https_server())
        self.clients = DispatchFactory()
        self.client_registry = Registry()
        self.client_registry.register("clients", "apprise", self.clients)
        self.scheduler = GatedScheduler()
        self.reports = Reports()
        self.now = 600_000
        self.secrets = UnusedSecrets()
        self.debug_enabled = False
        self.content_window = False
        self.summary_enabled = True
        self.summary_node = "summary"
        self.summary_timeout = 1.0
        self.max_event_bytes = 262_144
        self.event_budget_bytes = 500
        self.enterContext(patch(
            "relay_engine.application.polymarket_factory.PolymarketTop10Source", self.native,
        ))
        self.enterContext(patch(
            "relay_engine.application.client_registry.client_registry",
            return_value=self.client_registry,
        ))

    def configuration_text(self) -> str:
        dedup = ("{mode: content_window, window_seconds: 300}" if self.content_window
                 else "{mode: external_id}")
        return f"""
schema_version: 1
storage:
  sqlite_path: {json.dumps(str(self.path))}
engine:
  max_event_bytes: {self.max_event_bytes}
llm:
  default_node: summary
  nodes:
    summary: &summary_node
      base_url: {self.server.url}/v1
      api_key_env: LLM_LOOPBACK_KEY
      model: fixture-model
      timeout_seconds: 2
      request_timeout_seconds: 1
      max_concurrency: 1
      max_retries: 0
    alternate: *summary_node
sources:
  - id: feed
    plugin: polymarket_top10
    interval_seconds: 3600
    timeout_seconds: 4
    dedup: {dedup}
    options:
      debug: {str(self.debug_enabled).lower()}
      event_budget_bytes: {self.event_budget_bytes}
      llm_summary:
        enabled: {str(self.summary_enabled).lower()}
        node: {self.summary_node}
        timeout_seconds: {self.summary_timeout}
clients:
  - id: output
    plugin: apprise
targets:
  - id: destination
    client_id: output
    destination: {{url_env: OUTPUT_URL}}
routes:
  - id: forward
    source_ids: [feed]
    target_ids: [destination]
"""

    def configure(self) -> ParsedConfiguration:
        self.parsed = parse_configuration(self.configuration_text(), builtin_registry(), {
            "OUTPUT_URL": "fake://loopback", "LLM_LOOPBACK_KEY": "private-key-canary",
        })
        return self.parsed

    def native(
        self, settings: PolymarketSettings, *,
        on_parse_fallback: Callable[[int], None] | None = None,
        exclude_tag_ids: frozenset[str] = frozenset(),
    ) -> PolymarketTop10Source:
        return PolymarketTop10Source(
            settings, endpoint=self.server.url + "/events",
            on_parse_fallback=on_parse_fallback, exclude_tag_ids=exclude_tag_ids,
            client_factory=lambda: httpx.AsyncClient(
                verify=self.server.ssl_context, trust_env=False, follow_redirects=False,
                timeout=4, limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            ),
        )

    @asynccontextmanager
    async def scope(
        self, parsed: ParsedConfiguration, *, streaming: bool = False,
    ) -> AsyncIterator[PollingSession]:
        self.scheduler = GatedScheduler()
        context = (open_streaming(
            self.settings, parsed=parsed, secrets=self.secrets, reporter=self.reports,
            stream_reporter=StreamReports(), registry=None, llm_service=self.service,
            scheduler_factory=self.scheduler.factory, clock=lambda: self.now, jitter=lambda: 1.0,
        ) if streaming else open_polling(
            self.settings, parsed=parsed, secrets=self.secrets, reporter=self.reports,
            registry=None, llm_service=self.service, scheduler_factory=self.scheduler.factory,
            clock=lambda: self.now, jitter=lambda: 1.0,
        ))
        async with context as session:
            yield session

    async def poll(self) -> None:
        await asyncio.wait_for(self.scheduler.jobs[0].operation(), 5)

    async def deliver(self, session: PollingSession) -> DeliveryRequest:
        self.assertEqual(await session._router.run_once(), 1)
        self.assertEqual(await session._dispatcher.run_once(), 1)
        return self.clients.clients[-1].requests.get_nowait()

    def assert_durable(
        self, request: DeliveryRequest, expected: str, *, identity: str,
    ) -> None:
        content = assert_rich_content(request.content, expected)
        self.assertEqual((request.route_id, request.target_id), ("forward", "destination"))
        with closing(sqlite3.connect(self.path)) as connection:
            row = connection.execute(
                "SELECT e.payload_json, d.content_json, e.external_id, e.route_config_hash, "
                "e.status, d.status, d.attempts FROM incoming_events e "
                "JOIN deliveries d ON d.event_id=e.id WHERE d.id=? AND e.id=?",
                (request.delivery_id, request.event_id),
            ).fetchone()
            assert row is not None
            self.assertEqual(InboundMessage.model_validate_json(row[0]).content,
                             content)
            self.assertEqual(TextContent.model_validate_json(row[1]), content)
            self.assertEqual(row[2:4], (identity, self.parsed.snapshot.config_hash))
            self.assertEqual(row[4:], ("routed", "succeeded", 1))
            attempts = connection.execute(
                "SELECT attempt_no, outcome, finished_at_ms IS NOT NULL "
                "FROM delivery_attempts WHERE delivery_id=? ORDER BY attempt_no",
                (request.delivery_id,),
            ).fetchall()
            self.assertEqual(attempts, [(1, "success", 1)])
            snapshot = connection.execute(
                "SELECT rules_json FROM routing_snapshots WHERE config_hash=?",
                (self.parsed.snapshot.config_hash,),
            ).fetchone()
            self.assertEqual(snapshot, (self.parsed.snapshot.rules_json,))
            assert snapshot is not None
            self.assertNotIn("llm", json.loads(snapshot[0]))
            self.assertEqual(connection.execute("SELECT count(*) FROM dead_letters").fetchone(),
                             (0,))

    def assert_counts(self, events: int, deliveries: int) -> None:
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute(
                "SELECT (SELECT count(*) FROM incoming_events), "
                "(SELECT count(*) FROM deliveries), (SELECT count(*) FROM dead_letters)",
            ).fetchone(), (events, deliveries, 0))
