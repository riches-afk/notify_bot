from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.application.polymarket_factory import PolymarketTop10Factory
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.inbox import ExternalIdDedup
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.config_schema import DedupConfig, EngineConfig
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polymarket_fixture import polymarket_config, runtime_sources
from tests.application.source_runtime_fixture import source_configuration
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, response


class PolymarketRuntimeTests(IsolatedAsyncioTestCase):
    async def test_binds_native_source_when_each_default_runtime_is_entered(self) -> None:
        """Given schema-only metadata; When default paths fetch; Then both bind real adapters."""
        parsed = source_configuration([polymarket_config()])
        snapshot = parsed.snapshot
        descriptor = builtin_registry().get("sources", "polymarket_top10")
        self.assertTrue(descriptor.schema_only)
        self.assertIsNone(descriptor.factory)
        with https_server() as server:
            received: list[PolymarketSettings] = []

            def trusted_source(settings: PolymarketSettings) -> PolymarketTop10Source:
                received.append(settings)
                return PolymarketTop10Source(
                    settings, endpoint=server.url + "/events",
                    client_factory=lambda: httpx.AsyncClient(
                        verify=server.ssl_context, trust_env=False,
                    ),
                )

            with patch("relay_engine.application.polymarket_factory.PolymarketTop10Source",
                       trusted_source):
                for streaming in (False, True):
                    async with runtime_sources(parsed, streaming) as sources:
                        self.assertTrue(server.records.empty())
                        self.assertEqual(len(sources), 1)
                        self.assertEqual(sources[0].interval_seconds, 3600)
                        self.assertEqual(sources[0].binding.dedup_policy, ExternalIdDedup())
                        self.assertEqual(sources[0].binding.config_hash, snapshot.config_hash)
                        server.enqueue(response([event("1")]))
                        self.assertEqual(len((await sources[0].source.fetch(None)).events), 1)
                        server.records.get_nowait()
            self.assertEqual([item.max_decoded_response_bytes for item in received], [4096, 4096])
        self.assertIs(parsed.snapshot, snapshot)

    async def test_enforces_engine_cap_when_both_default_bindings_render_digest(self) -> None:
        """Given reduced engine caps; When runtime sources fetch; Then reject oversized events."""
        parsed = source_configuration([polymarket_config()])
        parsed = type(parsed)(parsed.config.model_copy(update={
            "engine": EngineConfig(max_event_bytes=250, max_batch_events=1),
        }), parsed.snapshot)
        with https_server() as server:
            def trusted_source(settings: PolymarketSettings) -> PolymarketTop10Source:
                self.assertEqual(settings.max_event_bytes, 250)
                return PolymarketTop10Source(
                    settings, endpoint=server.url + "/events",
                    client_factory=lambda: httpx.AsyncClient(
                        verify=server.ssl_context, trust_env=False,
                    ),
                )

            with patch("relay_engine.application.polymarket_factory.PolymarketTop10Source",
                       trusted_source):
                for streaming in (False, True):
                    async with runtime_sources(parsed, streaming) as sources:
                        server.enqueue(response([event("1", "x" * 500)]))
                        with self.assertRaises(SourceError) as raised:
                            await sources[0].source.fetch(None)
                        self.assertEqual(raised.exception.code, "limit")

    async def test_requires_executable_factory_when_registry_is_supplied(self) -> None:
        """Given explicit metadata; When entering either path; Then never substitute defaults."""
        parsed = source_configuration([polymarket_config()])
        for streaming in (False, True):
            with self.subTest(streaming=streaming), self.assertRaises(ConfigurationError):
                async with runtime_sources(parsed, streaming, builtin_registry()):
                    self.fail("schema descriptor is not executable")
            registry = Registry()
            registry.register("sources", "polymarket_top10", PolymarketTop10Factory())
            async with runtime_sources(parsed, streaming, registry) as sources:
                self.assertIsInstance(sources[0].source, PolymarketTop10Source)

    def test_rejects_configuration_when_source_policy_or_options_are_overridden(self) -> None:
        """Given invalid policy or endpoint options; When parsing; Then reject unsafe config."""
        invalid: tuple[dict[str, JsonValue], ...] = (
            {"interval_seconds": 60},
            {"dedup": {"mode": "content_window", "window_seconds": 3600}},
            {"options": {"url": "https://private.invalid"}},
            {"options": {"verify": False}}, {"options": {"limit": 5}},
        )
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(ConfigurationError):
                source_configuration([{**polymarket_config(), **changes}])

    async def test_rechecks_policy_when_parsed_configuration_is_modified(self) -> None:
        """Given a modified SourceConfig; When preflighting either runtime; Then reject policy."""
        original = source_configuration([polymarket_config()])
        for changes in (
            {"interval_seconds": 1},
            {"dedup": DedupConfig(mode="content_window", window_seconds=2)},
        ):
            source = original.config.sources[0].model_copy(update=changes)
            parsed = type(original)(original.config.model_copy(update={"sources": (source,)}),
                                    original.snapshot)
            for streaming in (False, True):
                with self.subTest(streaming=streaming), self.assertRaises(ConfigurationError):
                    async with runtime_sources(parsed, streaming):
                        self.fail("invalid source policy must fail preflight")
