import asyncio
import threading
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polling_session import PollingSession
from relay_engine.application.websocket_factory import WsJsonFactory
from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.source import StreamingSource
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.models import DeliveryRequest
from relay_engine.domain.streaming import FrameRejectionReason
from relay_engine.infrastructure.config import ParsedConfiguration, parse_configuration
from relay_engine.infrastructure.plugin_schemas import HttpOptions, WebSocketOptions
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.processing.factories import JSON_TO_TEXT_FACTORY
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.dispatcher_fixture import DispatchFactory
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.application.test_polling_session_https import TrustedHttpFactory
from tests.sources.ws_fixture import WssServer


class BoundedReports[Report: (PollingReport, StreamReport)]:
    def __init__(self) -> None:
        self.items: deque[Report] = deque(maxlen=128)
        self.queue: asyncio.Queue[Report] = asyncio.Queue(maxsize=128)

    def emit(self, report: Report) -> None:
        self.items.append(report)
        self.queue.put_nowait(report)

    async def wait(self, code: str, reason: str | None = None) -> Report:
        async with asyncio.timeout(15):
            while True:
                report = await self.queue.get()
                if report.code == code and (reason is None or report.reason == reason):
                    return report


@dataclass(frozen=True, slots=True)
class ObservedWsFactory:
    server: WssServer
    factory: WsJsonFactory
    sources: list[StreamingSource] = field(default_factory=list)
    options_schema: type[WebSocketOptions] = WebSocketOptions
    api_version: int = 1
    distribution_version: str = "test"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text", "json"}))

    def create(self, options: WebSocketOptions) -> StreamingSource:
        source = WsJsonSource(
            self.factory.execution_settings(options), self.factory.secrets,
            on_rejected=self.factory.on_rejected, ssl_context=self.server.ssl_context,
        )
        self.sources.append(source)
        return source


@dataclass(frozen=True, slots=True)
class ObservedHttpFactory(TrustedHttpFactory):
    sources: list[HttpJsonPollSource] = field(default_factory=list)

    def create(self, options: HttpOptions) -> HttpJsonPollSource:
        source = TrustedHttpFactory.create(self, options)
        self.sources.append(source)
        return source


class StreamingWssFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = TemporaryDirectory(prefix="relay-stream-acceptance-")
        self.addCleanup(directory.cleanup)
        self.settings = SqliteSettings(Path(directory.name) / "streaming.db")
        self.clients = DispatchFactory()
        self.secrets = RecordingSecrets({"WS_AUTH": "synthetic-wss-auth"})
        self.poll_reports = BoundedReports[PollingReport]()
        self.stream_reports = BoundedReports[StreamReport]()
        self.registry = Registry()
        self.registry.register("clients", "fake", self.clients)
        self.registry.register("processors", "json_to_text", JSON_TO_TEXT_FACTORY)
        self.tasks_before = asyncio.all_tasks() - {asyncio.current_task()}
        self.threads_before = set(threading.enumerate())
        self.diagnostics: deque[str] = deque(maxlen=16)
        loop = asyncio.get_running_loop()
        self.addCleanup(loop.set_exception_handler, loop.get_exception_handler())

        def diagnose[Value](loop: asyncio.AbstractEventLoop, context: dict[str, Value]) -> None:
            self.diagnostics.append(str(context.get("message")))

        loop.set_exception_handler(diagnose)
        self.enterContext(self.assertNoLogs(level="ERROR"))

    def websocket_factory(self, server: WssServer) -> ObservedWsFactory:
        def rejected(reason: FrameRejectionReason) -> None:
            self.stream_reports.emit(StreamReport("stream", "frame_rejected", reason))

        factory = ObservedWsFactory(server, WsJsonFactory(self.secrets, rejected))
        self.registry.register("sources", "ws_json", factory)
        return factory

    def configuration(self, ws_url: str, http_url: str | None = None) -> ParsedConfiguration:
        http_source = "" if http_url is None else f"""
  - id: feed
    plugin: http_json_poll
    interval_seconds: 1
    options:
      url: {http_url}
      items_path: items
      external_id_path: id
      content_path: body
      content_kind: json
      cursor_query_param: cursor
      next_checkpoint_path: next
"""
        return parse_configuration(f"""
schema_version: 1
engine:
  shutdown_grace_seconds: 3
sources:
  - id: stream
    plugin: ws_json
    options:
      url: {ws_url}
      headers: {{Authorization: '${{ENV:WS_AUTH}}'}}
      subscription_json: {{op: subscribe}}
      external_id_path: id
      content_path: body
      content_kind: json
      reconnect_max_seconds: 1
{http_source}
clients:
  - id: output
    plugin: fake
targets:
  - id: first
    client_id: output
    destination: {{url_env: FIRST_URL}}
  - id: second
    client_id: output
    destination: {{url_env: SECOND_URL}}
routes:
  - id: forward
    source_ids: {"[stream]" if http_url is None else "[stream, feed]"}
    processors:
      - plugin: json_to_text
        options: {{template: '{{title}}'}}
    target_ids: [first, second]
""", self.registry, {"WS_AUTH": "names-only", "FIRST_URL": "fake", "SECOND_URL": "fake"})

    @asynccontextmanager
    async def running(self, session: PollingSession) -> AsyncIterator[asyncio.Task[None]]:
        self.clients.clients[-1].requests = asyncio.Queue(maxsize=16)
        task = asyncio.create_task(session.run())
        try:
            yield task
        finally:
            session.stop()
            await asyncio.wait_for(task, 10)

    async def requests(self, count: int) -> list[DeliveryRequest]:
        async with asyncio.timeout(15):
            return [await self.clients.clients[-1].requests.get() for _ in range(count)]

    def assert_closed(self, factory: ObservedWsFactory) -> None:
        self.assertTrue(factory.sources)
        for source in factory.sources:
            assert isinstance(source, WsJsonSource)
            self.assertTrue(source._closed)
            self.assertIsNone(source._active)
        self.assertTrue(all(
            client.closed and client.active == 0 for client in self.clients.clients
        ))

    async def assert_drained(self) -> None:
        async with asyncio.timeout(10):
            await asyncio.get_running_loop().shutdown_default_executor()
        self.assertEqual(asyncio.all_tasks() - {asyncio.current_task()}, self.tasks_before)
        self.assertEqual(set(threading.enumerate()), self.threads_before)
        self.assertEqual(list(self.diagnostics), [])
