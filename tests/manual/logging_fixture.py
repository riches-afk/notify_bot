import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import ServerConnection
from websockets.http11 import Request, Response

from relay_engine.infrastructure.config import load_configuration
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.registry import builtin_registry
from tests.manual.entry_point_fixture import source_entry_point
from tests.manual.loopback_config import LoopbackConfiguration, loopback_configuration
from tests.manual.loopback_http import CursorRequest, HttpsFeed
from tests.manual.loopback_server import BoundedHandler, serve_loopback
from tests.manual.loopback_ws import WssFeed, WssProducer
from tests.manual.phase7_control_fixture import PrivatePlan
from tests.manual.phase7_control_io import BODY_CANARY, HEADER_CANARY, PATH_CANARY
from tests.manual.receipt_ledger import ReceiptLedger, receipt_ledger
from tests.manual.receipt_sink import ReceiptSink, _ReceiptHandler, receipt_sink
from tests.manual.source_plugin import factory
from tests.sources.tls_fixture import tls_certificate
from tests.sources.ws_fixture import wss_server

CURSOR_CANARY: Final = "logging-private-cursor-b784c2"


class LoggingFeed(HttpsFeed):
    def __init__(self) -> None:
        super().__init__(PrivatePlan(total=1), 1, 16)
        self.RequestHandlerClass = _LoggingFeedHandler
        self.header_seen = False
        self.cursor_seen = False

    def page(self, cursor: int) -> bytes:
        items = [self.plan.record("http", 0)] if cursor == 0 else []
        with self._record_lock:
            self.request_count += 1
            self.generated_events += len(items)
            self._records.append(CursorRequest(cursor))
        return json.dumps({"items": items, "next": CURSOR_CANARY}).encode()


class _LoggingFeedHandler(BoundedHandler):
    server: LoggingFeed

    def do_GET(self) -> None:
        self.server.header_seen = self.headers.get("Authorization") == HEADER_CANARY
        query = parse_qs(urlsplit(self.path).query, max_num_fields=1)
        values = query.get("cursor", [])
        if not self.server.header_seen or values not in ([], [CURSOR_CANARY]):
            self.server.record_error("request")
            self.respond(400)
            return
        self.server.cursor_seen = bool(values) or self.server.cursor_seen
        self.gated_response(200, self.server.page(int(bool(values))))


class _LoggingSinkHandler(_ReceiptHandler):
    server: ReceiptSink

    def do_POST(self) -> None:
        if self.path != f"/{PATH_CANARY}":
            self.server.record_error("destination")
            self.respond(400)
            return
        super().do_POST()


@dataclass(slots=True)
class WireCapture:
    websocket_headers: list[bool] = field(default_factory=list)

    def handshake(self, connection: ServerConnection, request: Request) -> Response | None:
        self.websocket_headers.append(request.headers.get("Authorization") == HEADER_CANARY)
        return None


@dataclass(frozen=True, slots=True)
class LoggingFixture:
    config: LoopbackConfiguration
    http: LoggingFeed
    ledger: ReceiptLedger
    environment: dict[str, str]
    wire: WireCapture
    initial: RelayConfig

    @property
    def canaries(self) -> tuple[str, ...]:
        return (HEADER_CANARY, BODY_CANARY, PATH_CANARY, CURSOR_CANARY,
                self.environment["PHASE7_FIRST_URL"], self.environment["PHASE7_SECOND_URL"],
                "https://", "wss://", "json://", "http://")

    def write(self, config: RelayConfig) -> None:
        self.config.path.write_text(config.model_dump_json(), encoding="utf-8")


@asynccontextmanager
async def logging_fixture(relay_path: Path) -> AsyncIterator[LoggingFixture]:
    before = asyncio.all_tasks()
    wire = WireCapture()
    producer = WssProducer(PrivatePlan(total=1))
    async with wss_server(producer, process_request=wire.handshake) as server:
        websocket = WssFeed(server, producer)
        with (source_entry_point() as entry, tls_certificate() as tls,
              receipt_ledger() as ledger, receipt_sink(ledger, "first") as first,
              receipt_sink(ledger, "second") as second):
            http = LoggingFeed()
            http.certificate_path = tls.certificate_path
            http.socket = tls.server_context.wrap_socket(
                http.socket, server_side=True, do_handshake_on_connect=False,
            )
            for sink in (first, second):
                sink.RequestHandlerClass = _LoggingSinkHandler
            with (serve_loopback(http),
                  loopback_configuration(http, websocket, (first, second)) as config):
                environment = config.environment(entry, relay_path)
                environment["LOGGING_AUTH"] = HEADER_CANARY
                for key in ("PHASE7_FIRST_URL", "PHASE7_SECOND_URL"):
                    environment[key] = environment[key].replace("synthetic-token", PATH_CANARY)
                registry = builtin_registry()
                registry.register("sources", "loopback_http", factory)
                with patch.dict(os.environ, environment, clear=True):
                    initial = load_configuration(config.path, registry).config
                initial = initial.model_copy(update={
                    "sources": tuple(source.model_copy(update={"options": source.options | {
                        "headers": {"Authorization": "${ENV:LOGGING_AUTH}"},
                    }}) for source in initial.sources),
                    "retry": initial.retry.model_copy(update={"delivery_max_attempts": 1}),
                })
                fixture = LoggingFixture(config, http, ledger, environment, wire, initial)
                try:
                    yield fixture
                finally:
                    producer.release.set()
    assert asyncio.all_tasks() == before, "logging fixture leaked a task"
    assert all(not item.thread.is_alive() and not item.handler_errors and not item.error_count
               for item in (http, first, second)), "logging fixture failed"
