from collections.abc import Callable
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.application.polymarket_factory import PolymarketTop10Factory
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.inbox import ContentWindowDedup, ExternalIdDedup
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.config_schema import DedupConfig, EngineConfig
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polymarket_fixture import polymarket_config, runtime_sources
from tests.application.source_runtime_fixture import http_config, source_configuration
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

            def trusted_source(
                settings: PolymarketSettings, *,
                on_parse_fallback: Callable[[int], None] | None = None,
                exclude_tag_ids: frozenset[str] = frozenset(),
            ) -> PolymarketTop10Source:
                received.append(settings)
                return PolymarketTop10Source(
                    settings, endpoint=server.url + "/events", on_parse_fallback=on_parse_fallback,
                    exclude_tag_ids=exclude_tag_ids,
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
            def trusted_source(
                settings: PolymarketSettings, *,
                on_parse_fallback: Callable[[int], None] | None = None,
                exclude_tag_ids: frozenset[str] = frozenset(),
            ) -> PolymarketTop10Source:
                self.assertEqual(settings.max_event_bytes, 250)
                return PolymarketTop10Source(
                    settings, endpoint=server.url + "/events", on_parse_fallback=on_parse_fallback,
                    exclude_tag_ids=exclude_tag_ids,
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

    def test_preserves_policy_when_positive_intervals_and_generic_dedup_are_selected(self) -> None:
        """Given supported policies; When parsing; Then preserve intervals and dedup settings."""
        for interval in (1, 30, 60, 3599, 3600, 7200):
            for dedup in (DedupConfig(), DedupConfig(mode="content_window", window_seconds=300)):
                configured: dict[str, JsonValue] = {
                    **polymarket_config(), "interval_seconds": interval,
                    "dedup": dedup.model_dump(mode="json"), "timeout_seconds": 37,
                }

                with self.subTest(interval=interval, dedup=dedup):
                    parsed = source_configuration([configured])

                    source, = parsed.config.sources
                    self.assertEqual(source.interval_seconds, interval)
                    self.assertEqual(source.timeout_seconds, 37)
                    self.assertEqual(source.dedup, dedup)

    def test_uses_generic_defaults_when_interval_and_dedup_are_omitted(self) -> None:
        """Given no policy overrides; When parsing Polymarket; Then retain generic defaults."""
        configured = polymarket_config()
        configured.pop("interval_seconds")

        parsed = source_configuration([configured])

        source, = parsed.config.sources
        self.assertEqual(source.interval_seconds, 60)
        self.assertEqual(source.timeout_seconds, 15)
        self.assertEqual(source.dedup, DedupConfig(mode="external_id"))

    def test_rejects_configuration_when_source_schema_or_options_are_invalid(self) -> None:
        """Given invalid intervals, dedup or endpoint options; When parsing; Then reject them."""
        invalid: tuple[dict[str, JsonValue], ...] = (
            {"interval_seconds": 0}, {"interval_seconds": -1}, {"interval_seconds": 1.5},
            {"dedup": {"mode": "content_window"}},
            {"dedup": {"mode": "content_window", "window_seconds": 0}},
            {"dedup": {"mode": "unsupported"}},
            {"options": {"url": "https://private.invalid"}},
            {"options": {"verify": False}}, {"options": {"limit": 5}},
            {"options": {"debug": "true"}}, {"options": {"debug": "false"}},
            {"options": {"debug": 0}}, {"options": {"debug": 1}},
            {"options": {"debug": None}}, {"options": {"debug": []}},
            {"options": {"debug": {}}},
        )
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(ConfigurationError):
                source_configuration([{**polymarket_config(), **changes}])

    async def test_binds_policy_when_valid_parsed_configuration_is_modified(self) -> None:
        """Given operator policies; When preflighting both runtimes; Then forward them unchanged."""
        other_source = http_config()
        other_options = other_source["options"]
        assert isinstance(other_options, dict)
        other_options.pop("headers")
        original = source_configuration([polymarket_config(), other_source])
        received: list[PolymarketSettings] = []

        def configured_source(
            settings: PolymarketSettings, *,
            on_parse_fallback: Callable[[int], None] | None = None,
            exclude_tag_ids: frozenset[str] = frozenset(),
        ) -> PolymarketTop10Source:
            received.append(settings)
            return PolymarketTop10Source(
                settings, on_parse_fallback=on_parse_fallback, exclude_tag_ids=exclude_tag_ids,
            )

        with patch("relay_engine.application.polymarket_factory.PolymarketTop10Source",
                   configured_source):
            for interval, debug in ((1, None), (30, False), (60, True), (3599, None),
                                    (3600, False), (7200, True)):
                for dedup, policy in (
                    (DedupConfig(), ExternalIdDedup()),
                    (DedupConfig(mode="content_window", window_seconds=300),
                     ContentWindowDedup(300)),
                ):
                    source = original.config.sources[0].model_copy(update={
                        "interval_seconds": interval, "dedup": dedup, "timeout_seconds": 37,
                        "options": {} if debug is None else {"debug": debug},
                    })
                    parsed = type(original)(
                        original.config.model_copy(update={
                            "sources": (source, original.config.sources[1]),
                        }),
                        original.snapshot,
                    )
                    for streaming in (False, True):
                        with self.subTest(interval=interval, dedup=dedup, streaming=streaming):
                            async with runtime_sources(parsed, streaming) as sources:
                                owned, other = sources
                                self.assertEqual(owned.interval_seconds, interval)
                                self.assertEqual(owned.binding.timeout_seconds, 37)
                                self.assertEqual(owned.binding.dedup_policy,
                                                 ExternalIdDedup() if debug else policy)
                                self.assertEqual(other.binding.dedup_policy, ContentWindowDedup(10))
                                self.assertEqual(owned.binding.config_hash,
                                                 original.snapshot.config_hash)
                                self.assertEqual(received[-1].timeout_seconds, 37)
                                self.assertEqual(received[-1].debug, bool(debug))

    async def test_rejects_interval_when_modified_configuration_bypasses_schema(self) -> None:
        """Given non-positive or non-integer intervals; When preflighting; Then reject them."""
        original = source_configuration([polymarket_config()])
        for interval in (0, -1, True, False, 1.5, 3600.0):
            source = original.config.sources[0].model_copy(update={"interval_seconds": interval})
            parsed = type(original)(original.config.model_copy(update={"sources": (source,)}),
                                    original.snapshot)
            for streaming in (False, True):
                with (self.subTest(interval=interval, streaming=streaming),
                      self.assertRaises(ConfigurationError)):
                    async with runtime_sources(parsed, streaming):
                        self.fail("invalid interval must fail preflight")

    async def test_requires_window_when_modified_configuration_bypasses_schema(self) -> None:
        """Given no content window; When preflighting; Then reject incomplete dedup settings."""
        original = source_configuration([polymarket_config()])
        source = original.config.sources[0].model_copy(update={
            "dedup": DedupConfig().model_copy(update={"mode": "content_window"}),
        })
        parsed = type(original)(original.config.model_copy(update={"sources": (source,)}),
                                original.snapshot)
        for streaming in (False, True):
            with self.subTest(streaming=streaming), self.assertRaises(ConfigurationError):
                async with runtime_sources(parsed, streaming):
                    self.fail("missing content window must fail preflight")
