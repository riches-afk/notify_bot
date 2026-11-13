import asyncio
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import Registry, builtin_registry
from tests.application.runtime_fixture import RuntimeFixture
from tests.application.source_runtime_fixture import RecordingSecrets, RecordingSourceFactory
from tests.application.test_network_runtime import source_scope
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.test_network_proxy_enabled import proxy_text


class DisabledProxyCompositionTests(IsolatedAsyncioTestCase):
    async def test_accepts_custom_source_registry_when_proxy_is_omitted_or_disabled(self) -> None:
        """Given disabled auth and custom source; When either runtime opens; Then bind directly."""
        for enabled in (None, False):
            for streaming in (False, True):
                with self.subTest(enabled=enabled, streaming=streaming):
                    factory = RecordingSourceFactory()
                    registry = Registry()
                    registry.register("sources", "recording", factory)
                    parsed = parse_configuration(proxy_text(enabled, """schema_version: 1
sources:
  - {id: custom, plugin: recording}
"""), registry, {})

                    async with source_scope(parsed, streaming, registry):
                        self.assertEqual(factory.events, ["create:0"])

                    self.assertEqual(factory.events, ["create:0", "close:0"])

    async def test_accepts_client_registry_when_proxy_is_omitted_or_disabled(self) -> None:
        """Given disabled proxy auth and supplied registry; When clients open; Then allow it."""
        for enabled in (None, False):
            with self.subTest(enabled=enabled):
                parsed = parse_configuration(proxy_text(enabled), builtin_registry(), {})
                registry = Registry()
                secrets = RecordingSecrets()

                async with open_client_runtime(
                    parsed.config, secrets=secrets, registry=registry, client_ids=(),
                ) as runtime:
                    self.assertIs(runtime.registry, registry)

                self.assertEqual(secrets.lookups, [])

    async def test_binds_apprise_when_proxy_is_omitted_or_disabled(self) -> None:
        """Given active Apprise and absent proxy secrets; When clients open; Then build Apprise."""
        for enabled in (None, False):
            with self.subTest(enabled=enabled):
                parsed = parse_configuration(
                    proxy_text(enabled, MINIMAL), builtin_registry(), ENVIRONMENT,
                )
                secrets = RecordingSecrets()

                async with open_client_runtime(parsed.config, secrets=secrets) as runtime:
                    self.assertEqual(tuple(runtime.clients), (parsed.config.clients[0].id,))

                self.assertEqual(secrets.lookups, [])


class DisabledProxyRuntimeTests(RuntimeFixture):
    async def test_allows_session_factory_when_proxy_enabled_flag_is_omitted(self) -> None:
        """Given omitted proxy flag; When Runtime uses injected factory; Then run without auth."""
        await self._run_with_disabled_proxy(None)

    async def test_allows_session_factory_when_proxy_enabled_flag_is_false(self) -> None:
        """Given false proxy flag; When Runtime uses injected factory; Then run without auth."""
        await self._run_with_disabled_proxy(False)

    async def _run_with_disabled_proxy(self, enabled: bool | None) -> None:
        network = parse_configuration(proxy_text(enabled), builtin_registry(), {}).config.network
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "network": network,
        }))
        self.check.return_value = self.parsed

        with patch.dict("os.environ", {}, clear=True):
            running = asyncio.create_task(self.runtime.run())
            try:
                await asyncio.wait_for(self.scheduler.started.wait(), 5)
                self.assertIs(self.received, self.parsed)
                self.assertIsNotNone(self.session)
            finally:
                self.runtime.stop()
                await asyncio.wait_for(running, 5)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)
