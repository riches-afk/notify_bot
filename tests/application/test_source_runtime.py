import asyncio
from dataclasses import FrozenInstanceError
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.source_runtime import open_source_runtime
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.inbox import ContentWindowDedup
from relay_engine.infrastructure.config_schema import SourceConfig
from relay_engine.infrastructure.registry import Registry, builtin_registry
from tests.application.source_runtime_fixture import (
    RecordingSecrets,
    RecordingSourceFactory,
    http_config,
    source_configuration,
)


class SourceRuntimeTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.factory = RecordingSourceFactory()
        self.registry = Registry()
        self.registry.register("sources", "recording", self.factory)
        self.parsed = source_configuration([
            {"id": "first", "plugin": "recording"},
            {"id": "second", "plugin": "recording"},
        ], self.registry)
        self.secrets = RecordingSecrets()

    async def test_owns_enabled_sources_when_runtime_opens(self) -> None:
        """Given executable sources; When entering; Then bind without tasks or fetch calls."""
        tasks = asyncio.all_tasks()
        async with open_source_runtime(
            self.parsed, secrets=self.secrets, registry=self.registry,
        ) as owned:
            self.assertEqual(tuple(item.binding.source_id for item in owned), ("first", "second"))
            self.assertEqual(owned[0].binding.config_hash, self.parsed.snapshot.config_hash)
            self.assertEqual(owned[0].interval_seconds, 60)
            self.assertEqual(asyncio.all_tasks(), tasks)
            with self.assertRaises(FrozenInstanceError):
                attribute = "interval_seconds"
                setattr(owned[0], attribute, 9)
        self.assertEqual(self.factory.events, ["create:0", "create:1", "close:1", "close:0"])
        self.assertEqual(self.secrets.lookups, [])

    async def test_closes_partial_runtime_when_later_factory_raises(self) -> None:
        """Given a created source; When another factory fails; Then close the first."""
        self.factory.fail_at = 1
        with self.assertRaises(LookupError):
            async with open_source_runtime(
                self.parsed, secrets=self.secrets, registry=self.registry,
            ):
                self.fail("factory defect must precede yield")
        self.assertEqual(self.factory.events, ["create:0", "close:0"])

    async def test_rejects_all_preflight_when_later_plugin_is_unsupported(self) -> None:
        """Given an unsupported enabled source; When entering; Then create no earlier source."""
        for plugin in ("unknown", "ws_json", "http_json_poll"):
            registry = builtin_registry()
            registry.register("sources", "recording", self.factory)
            unsupported = SourceConfig(id="bad", plugin=plugin)
            config = self.parsed.config.model_copy(update={
                "sources": (self.parsed.config.sources[0], unsupported),
            })
            parsed = type(self.parsed)(config, self.parsed.snapshot)
            with self.subTest(plugin=plugin), self.assertRaises(ConfigurationError):
                async with open_source_runtime(parsed, secrets=self.secrets, registry=registry):
                    self.fail("unsupported source reached caller")
        self.assertEqual(self.factory.events, [])

    async def test_skips_disabled_sources_when_plugin_or_secret_is_unavailable(self) -> None:
        """Given disabled incompatible configuration; When opening; Then build enabled only."""
        disabled = SourceConfig(id="disabled", plugin="missing", enabled=False)
        config = self.parsed.config.model_copy(update={
            "sources": (*self.parsed.config.sources, disabled),
        })
        async with open_source_runtime(
            type(self.parsed)(config, self.parsed.snapshot),
            secrets=self.secrets, registry=self.registry,
        ) as owned:
            self.assertEqual(len(owned), 2)

    async def test_rejects_default_websocket_when_enabled(self) -> None:
        """Given a valid websocket schema; When opening HTTP runtime; Then reject execution."""
        parsed = source_configuration([{
            "id": "ws", "plugin": "ws_json",
            "dedup": {"mode": "content_window", "window_seconds": 2},
            "options": {"url": "wss://unused.invalid", "content_path": "payload",
                        "content_kind": "json"},
        }])
        with self.assertRaises(ConfigurationError):
            async with open_source_runtime(parsed, secrets=self.secrets):
                self.fail("schema-only websocket must not be skipped")

    async def test_rejects_websocket_when_supplied_factory_claims_polling(self) -> None:
        """Given reserved websocket metadata; When opening; Then reject the unsupported Source."""
        registry = Registry()
        registry.register("sources", "ws_json", self.factory)
        parsed = source_configuration([{"id": "ws", "plugin": "ws_json"}], registry)
        with self.assertRaises(ConfigurationError):
            async with open_source_runtime(parsed, secrets=self.secrets, registry=registry):
                self.fail("websocket execution is outside this runtime")
        self.assertEqual(self.factory.sources, [])

    async def test_checks_relevant_secrets_when_default_http_is_bound(self) -> None:
        """Given missing source credentials; When entering; Then fail before SDK allocation."""
        parsed = source_configuration([http_config()])
        with (
            patch("httpx.AsyncClient", side_effect=AssertionError("SDK allocated")),
            self.assertRaises(ConfigurationError),
        ):
            async with open_source_runtime(parsed, secrets=self.secrets):
                self.fail("missing secret reached caller")
        self.assertEqual(self.secrets.lookups, ["POLL_AUTH"])

    async def test_binds_http_per_source_when_policy_and_limits_differ(self) -> None:
        """Given two HTTP sources; When entering; Then bind distinct source policies lazily."""
        first, second = http_config("first"), http_config("second")
        second["timeout_seconds"], second["interval_seconds"] = 9, 13
        parsed = source_configuration([first, second])
        secrets = RecordingSecrets({"POLL_AUTH": "private-placeholder"})
        with patch("httpx.AsyncClient", side_effect=AssertionError("SDK allocated")):
            async with open_source_runtime(
                parsed, secrets=secrets, max_decoded_response_bytes=1234,
            ) as owned:
                self.assertEqual([item.binding.timeout_seconds for item in owned], [3, 9])
                self.assertEqual([item.interval_seconds for item in owned], [7, 13])
                self.assertEqual(owned[0].binding.dedup_policy, ContentWindowDedup(10))
                self.assertIsNot(owned[0].source, owned[1].source)
        self.assertEqual(secrets.lookups, ["POLL_AUTH", "POLL_AUTH"])

    async def test_drains_reverse_cleanup_when_exit_is_repeatedly_cancelled(self) -> None:
        """Given blocked cleanup; When cancelling exit repeatedly; Then retain ownership."""
        context = open_source_runtime(self.parsed, secrets=self.secrets, registry=self.registry)
        await context.__aenter__()
        source = self.factory.sources[-1]
        source.gate = asyncio.Event()
        closing = asyncio.create_task(context.__aexit__(None, None, None))
        try:
            await source.started.wait()
            for _ in range(3):
                closing.cancel()
                tick = asyncio.get_running_loop().create_future()
                asyncio.get_running_loop().call_soon(tick.set_result, None)
                await tick
                self.assertFalse(closing.done())
        finally:
            source.gate.set()
            result = await asyncio.gather(closing, return_exceptions=True)
        self.assertIsInstance(result[0], asyncio.CancelledError)
        self.assertEqual(self.factory.events[-2:], ["close:1", "close:0"])

    async def test_preserves_cleanup_failure_when_late_close_raises(self) -> None:
        """Given a failing close; When exiting; Then close siblings and propagate its identity."""
        failure = RuntimeError("synthetic close defect")
        with self.assertRaises(RuntimeError) as raised:
            async with open_source_runtime(
                self.parsed, secrets=self.secrets, registry=self.registry,
            ):
                self.factory.sources[-1].failure = failure
        self.assertIs(raised.exception, failure)
        self.assertEqual(self.factory.events[-2:], ["close:1", "close:0"])
