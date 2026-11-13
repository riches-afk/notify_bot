from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.application.source_runtime import open_source_runtime
from relay_engine.application.streaming_source_runtime import open_streaming_source_runtime
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.config_schema import ClientConfig, RelayConfig, SourceConfig
from relay_engine.infrastructure.registry import Registry
from tests.application.source_runtime_fixture import RecordingSecrets, source_configuration
from tests.application.ws_supervisor_fixture import StreamReports


def proxy_configuration(parsed: ParsedConfiguration, *, authenticated: bool = False
                        ) -> ParsedConfiguration:
    proxy: dict[str, str | bool] = {"enabled": True, "url": "socks5://proxy.invalid:1080"}
    if authenticated:
        proxy.update(username_env="PROXY_USER", password_env="PROXY_PASSWORD")
    config = RelayConfig.model_validate({
        **parsed.config.model_dump(mode="json"), "network": {"proxy": proxy},
    })
    return replace(parsed, config=config)


@asynccontextmanager
async def source_scope(parsed: ParsedConfiguration, streaming: bool,
                       registry: Registry | None = None) -> AsyncIterator[None]:
    if streaming:
        async with open_streaming_source_runtime(
            parsed, secrets=RecordingSecrets(), reporter=StreamReports(), registry=registry,
        ):
            yield
    else:
        async with open_source_runtime(parsed, secrets=RecordingSecrets(), registry=registry):
            yield


class NetworkRuntimeTests(IsolatedAsyncioTestCase):
    async def test_rejects_registry_when_proxy_sources_have_custom_bindings(self) -> None:
        """Given an executable injected HTTP factory; When proxied; Then reject before create."""
        parsed = proxy_configuration(source_configuration([{
            "id": "feed", "plugin": "http_json_poll", "options": {
                "url": "https://unused.invalid", "content_path": "body", "content_kind": "text",
                "external_id_path": "id",
            },
        }]))
        registry = Registry()
        registry.register("sources", "http_json_poll", HttpJsonPollFactory(RecordingSecrets()))
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                with self.assertRaises(ConfigurationError) as raised:
                    async with source_scope(parsed, streaming, registry):
                        self.fail("supplied registry bypassed global proxy")
                self.assertEqual(raised.exception.path, "network.proxy")

    async def test_rejects_plugins_when_source_discovery_would_precede_policy(self) -> None:
        """Given unsupported source metadata; When opening; Then fail before discovery."""
        parsed = proxy_configuration(source_configuration([]))
        parsed = replace(parsed, config=parsed.config.model_copy(update={
            "sources": (SourceConfig(id="custom", plugin="private-unsupported-source"),),
        }))
        for streaming in (False, True):
            module = "streaming_source_runtime" if streaming else "source_runtime"
            with self.subTest(streaming=streaming), patch(
                f"relay_engine.application.{module}.source_registry",
                side_effect=AssertionError("discovery before policy"),
            ):
                with self.assertRaises(ConfigurationError) as raised:
                    async with source_scope(parsed, streaming):
                        self.fail("unsupported source reached caller")
                self.assertEqual(raised.exception.path, "sources.0.plugin")
                self.assertNotIn("private-unsupported-source", str(raised.exception))

    async def test_rejects_clients_when_selection_excludes_unsupported_binding(self) -> None:
        """Given enabled unused clients; When selecting none; Then fail before guard/runner."""
        parsed = proxy_configuration(source_configuration([]))
        for plugin in ("apprise", "private-unsupported-client"):
            config = parsed.config.model_copy(update={
                "clients": (ClientConfig(id="unused", plugin=plugin),),
            })
            with self.subTest(plugin=plugin), patch(
                "relay_engine.application.client_runtime.SdkLoggingGuard",
                side_effect=AssertionError("resources before policy"),
            ):
                with self.assertRaises(ConfigurationError) as raised:
                    async with open_client_runtime(
                        config, secrets=RecordingSecrets(), client_ids=(),
                    ):
                        self.fail("client selection bypassed proxy policy")
                self.assertEqual(raised.exception.path, "clients.0.plugin")
                self.assertNotIn("private-unsupported-client", str(raised.exception))

    async def test_rejects_registry_when_proxy_client_selection_is_empty(self) -> None:
        """Given injected registry and no selected clients; When proxied; Then still reject."""
        config = proxy_configuration(source_configuration([])).config
        with self.assertRaises(ConfigurationError) as raised:
            async with open_client_runtime(
                config, secrets=RecordingSecrets(), registry=Registry(), client_ids=(),
            ):
                self.fail("empty selection bypassed registry policy")
        self.assertEqual(raised.exception.path, "network.proxy")

    async def test_checks_full_graph_when_source_opener_has_unused_apprise(self) -> None:
        """Given unused enabled Apprise; When either source owner opens; Then fail cold."""
        parsed = proxy_configuration(source_configuration([]))
        parsed = replace(parsed, config=parsed.config.model_copy(update={
            "clients": (ClientConfig(id="unused", plugin="apprise"),),
        }))
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                with self.assertRaises(ConfigurationError) as raised:
                    async with source_scope(parsed, streaming):
                        self.fail("source-only opening bypassed full graph validation")
                self.assertEqual(raised.exception.path, "clients.0.plugin")

    async def test_allows_registry_when_no_proxy_is_configured(self) -> None:
        """Given no proxy and an injected registry; When selecting none; Then stay compatible."""
        secrets = RecordingSecrets()
        registry = Registry()
        async with open_client_runtime(
            source_configuration([]).config, secrets=secrets, registry=registry, client_ids=(),
        ) as runtime:
            self.assertIs(runtime.registry, registry)
        self.assertEqual(secrets.lookups, [])
