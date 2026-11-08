import asyncio
from dataclasses import dataclass
from unittest.mock import patch

import httpx

from relay_engine.application.polling import open_polling
from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.domain.models import TextContent
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.plugin_schemas import HttpOptions
from relay_engine.infrastructure.registry import Registry
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from tests.application.polling_fixture import PollingFixture
from tests.sources.http_fixture import HttpResponse, HttpsServer, https_server


@dataclass(frozen=True, slots=True)
class TrustedHttpFactory:
    server: HttpsServer
    factory: HttpJsonPollFactory
    options_schema: type[HttpOptions] = HttpOptions
    api_version: int = 1
    distribution_version: str = "test"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text", "json"}))

    def create(self, options: HttpOptions) -> HttpJsonPollSource:
        return HttpJsonPollSource(
            self.factory.execution_settings(options), self.factory.secrets,
            client_factory=lambda: httpx.AsyncClient(
                verify=self.server.ssl_context, trust_env=False, timeout=2,
            ),
        )


class PollingHttpsTests(PollingFixture):
    async def test_runs_native_intervals_when_https_events_repeat_across_restart(self) -> None:
        """Given TLS and native intervals; When reopened; Then replay creates no new send."""
        before = asyncio.all_tasks()
        with https_server() as server:
            registry = Registry()
            registry.register("sources", "http_json_poll", TrustedHttpFactory(
                server, HttpJsonPollFactory(self.secrets),
            ))
            registry.register("clients", "fake", self.clients)
            parsed = parse_configuration(f"""
schema_version: 1
sources:
  - id: feed
    plugin: http_json_poll
    interval_seconds: 1
    options:
      url: {server.url}
      items_path: items
      external_id_path: id
      content_path: body
      content_kind: text
      cursor_query_param: cursor
      next_checkpoint_path: next
clients:
  - id: output
    plugin: fake
targets:
  - id: destination
    client_id: output
    destination: {{url_env: OUTPUT_URL}}
routes:
  - id: route
    source_ids: [feed]
    target_ids: [destination]
""", registry, {"OUTPUT_URL": "placeholder"})
            for cycle in range(2):
                server.enqueue(HttpResponse(body=(
                    b'{"items":[{"id":"stable","body":"TLS message"}],"next":"page-2"}'
                )))
                async with open_polling(
                    self.settings, parsed=parsed, secrets=self.secrets, reporter=self.reports,
                    registry=registry,
                ) as session:
                    self.assertTrue(server.records.empty())
                    running = asyncio.create_task(session.run())
                    try:
                        report = await asyncio.wait_for(self.reports.queue.get(), 5)
                        self.assertEqual(report.code, "poll_ok")
                        if cycle == 0:
                            request = await asyncio.wait_for(
                                self.clients.clients[-1].requests.get(), 5,
                            )
                            self.assertEqual(request.content, TextContent(text="TLS message"))
                        self.assertEqual(await session.repository.get_checkpoint("feed"), "page-2")
                    finally:
                        session.stop()
                        await asyncio.wait_for(running, 5)
                record = server.records.get_nowait()
                self.assertEqual(record.query, "" if cycle == 0 else "cursor=page-2")

        self.assertEqual([len(client.sent) for client in self.clients.clients], [1, 0])
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_rejects_fresh_admission_when_native_callback_is_queued_after_stop(self) -> None:
        """Given native scheduling; When stopped before queued callback entry; Then never fetch."""
        async with open_polling(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
            registry=self.registry,
        ) as session:
            running = asyncio.create_task(session.run())
            started = asyncio.Event()
            original = session._lifecycle.scheduler.start

            def start() -> None:
                original()
                started.set()

            with patch.object(session._lifecycle.scheduler, "start", start):
                await asyncio.wait_for(started.wait(), 5)
                session.stop()
                await session._poll(0)
                await asyncio.wait_for(running, 5)

        self.assertEqual(self.sources.sources[0].checkpoints, [])
