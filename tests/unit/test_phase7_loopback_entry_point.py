import asyncio
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from tests.manual.entry_point_fixture import source_entry_point
from tests.manual.loopback_http import https_feed
from tests.manual.loopback_payloads import EventPlan
from tests.manual.loopback_ws import websocket_feed

ROOT = Path(__file__).resolve().parents[2]
RELAY_PATH = Path(os.environ.get("PHASE7_RELAY_PATH", str(ROOT / "src"))).resolve()


class EntryPointTests(IsolatedAsyncioTestCase):
    async def child(
        self, args: tuple[str, ...], environment: dict[str, str],
    ) -> tuple[int, str, str]:
        process = await asyncio.create_subprocess_exec(
            sys.executable, *args, env=environment, cwd=environment["FIXTURE_CWD"],
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(10):
                stdout, stderr = await process.communicate()
        finally:
            if process.returncode is None:
                process.kill()
                await process.communicate()
        assert process.returncode is not None
        return process.returncode, stdout.decode(), stderr.decode()

    async def test_discovers_schema_when_ca_is_missing_in_fresh_child(self) -> None:
        """Given temporary metadata and no CA; When discovering/checking; Then no factory I/O."""
        with source_entry_point() as plugin, TemporaryDirectory() as directory:
            config = Path(directory) / "config.yaml"
            config.write_text("""schema_version: 1
sources:
  - id: feed
    plugin: loopback_http
    options:
      url: https://127.0.0.1:1
      items_path: items
      external_id_path: id
      content_path: body
      content_kind: json
""", encoding="utf-8")
            environment = plugin.environment(RELAY_PATH)
            environment.pop("LOOPBACK_HTTP_CA", None)
            environment["FIXTURE_CWD"] = directory
            environment["EXPECTED_RELAY_PATH"] = str(RELAY_PATH)
            code = """import os
from pathlib import Path
from importlib.metadata import entry_points
import relay_engine
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.plugin_schemas import HttpOptions
assert Path(relay_engine.__file__).is_relative_to(Path(os.environ['EXPECTED_RELAY_PATH']))
entry, = (entry for entry in entry_points(group='relay_engine.sources')
          if entry.name == 'loopback_http')
assert entry.value == 'tests.manual.source_plugin:factory'
assert entry.dist.name == 'relay-phase7-loopback-fixture'
registry = builtin_registry()
registry.discover()
plugin = registry.get('sources', 'loopback_http')
assert plugin.options_schema is HttpOptions
assert not plugin.schema_only
assert plugin.factory is not None
print(plugin.distribution_version)
"""

            discovered = await self.child(("-c", code), environment)
            checked = await self.child(("-m", "relay_engine", "config", "check", "-c", str(config)),
                                       environment)

            self.assertEqual(discovered, (0, "0.0.0\n", ""))
            self.assertEqual(checked[0], 0, checked)
            self.assertEqual(checked[2], "")
            contents = await asyncio.to_thread(
                lambda: sorted(path.name for path in Path(directory).iterdir()),
            )
            self.assertEqual(contents, ["config.yaml"])

    async def test_fetches_https_when_child_discovers_executable_entry_point(self) -> None:
        """Given real TLS/metadata; When a fresh child creates/fetches; Then use the real Source."""
        with source_entry_point() as plugin, https_feed(EventPlan(total=2)) as server:
            environment = plugin.environment(RELAY_PATH, https_ca=server.certificate_path)
            environment["FIXTURE_CWD"] = str(plugin.path)
            environment["FEED_OPTIONS"] = server.options().model_dump_json()
            code = """import asyncio, os
from contextlib import aclosing
from relay_engine.contracts.source import PollingSource
from relay_engine.infrastructure.registry import builtin_registry
async def main():
    registry = builtin_registry()
    registry.discover()
    plugin = registry.get('sources', 'loopback_http')
    source = plugin.factory(plugin.options_schema.model_validate_json(os.environ['FEED_OPTIONS']))
    assert isinstance(source, PollingSource)
    async with aclosing(source):
        batch = await source.fetch(None)
        print(','.join(event.external_id for event in batch.events))
asyncio.run(main())
"""

            result = await self.child(("-c", code), environment)

            self.assertEqual(result, (0, "http-00000,http-00001\n", ""))
            self.assertEqual(server.request_count, 1)

    async def test_streams_verified_wss_when_child_only_ca_environment_is_set(self) -> None:
        """Given a WSS CA only in the child; When default WS factory streams; Then verify TLS."""
        previous = os.environ.get("SSL_CERT_FILE")
        async with websocket_feed(EventPlan(total=2)) as feed:
            with source_entry_point() as plugin:
                environment = plugin.environment(RELAY_PATH, wss_ca=feed.server.certificate_path)
                environment["FIXTURE_CWD"] = str(plugin.path)
                environment["FEED_OPTIONS"] = feed.options().model_dump_json()
                code = """import asyncio, os
from contextlib import aclosing
from relay_engine.application.websocket_factory import WsJsonFactory
from relay_engine.infrastructure.plugin_schemas import WebSocketOptions
from relay_engine.infrastructure.secrets import SecretResolver
async def main():
    source = WsJsonFactory(SecretResolver({}), lambda reason: None).create(
        WebSocketOptions.model_validate_json(os.environ['FEED_OPTIONS']))
    async with aclosing(source), aclosing(source.stream(None)) as stream:
        for _ in range(2):
            print((await anext(stream)).events[0].external_id)
asyncio.run(main())
"""

                result = await self.child(("-c", code), environment)

                self.assertEqual(result, (0, "ws-00000\nws-00001\n", ""))
                self.assertEqual(feed.producer.connections, 1)
        self.assertEqual(os.environ.get("SSL_CERT_FILE"), previous)
