import asyncio
import gc
from dataclasses import dataclass
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.source_registry import source_registry
from relay_engine.application.source_runtime import open_source_runtime
from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.registry import Registry, builtin_registry
from tests.application.source_runtime_fixture import (
    EmptyOptions,
    RecordingSecrets,
    RecordingSourceFactory,
    http_config,
    source_configuration,
)


class SourceRuntimeCleanupTests(IsolatedAsyncioTestCase):
    async def test_closes_invalid_adapter_when_factory_returns_nonpolling_source(self) -> None:
        """Given a nonpolling Source; When checking its contract; Then close before failure."""
        closed = asyncio.Event()

        @dataclass(slots=True)
        class CloseOnlySource:
            async def aclose(self) -> None:
                closed.set()

        @dataclass(slots=True)
        class CloseOnlyFactory:
            options_schema: type[EmptyOptions] = EmptyOptions
            api_version: int = 1
            distribution_version: str = "test"
            capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"json"}))

            def create(self, config: EmptyOptions) -> CloseOnlySource:
                return CloseOnlySource()

        registry = Registry()
        registry.register("sources", "close_only", CloseOnlyFactory())
        parsed = source_configuration([{"id": "feed", "plugin": "close_only"}], registry)
        with self.assertRaises(ConfigurationError):
            async with open_source_runtime(parsed, secrets=RecordingSecrets(), registry=registry):
                self.fail("nonpolling adapter reached caller")
        self.assertTrue(closed.is_set())

    async def test_retrieves_late_error_when_cleanup_is_repeatedly_cancelled(self) -> None:
        """Given cancelled cleanup; When close later fails; Then drain without diagnostics."""
        factory = RecordingSourceFactory()
        registry = Registry()
        registry.register("sources", "recording", factory)
        parsed = source_configuration([{"id": "feed", "plugin": "recording"}], registry)
        context = open_source_runtime(parsed, secrets=RecordingSecrets(), registry=registry)
        await context.__aenter__()
        source = factory.sources[0]
        source.gate = asyncio.Event()
        failure = RuntimeError("synthetic late close error")
        source.failure = failure
        messages: list[str] = []
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()

        def report[Value](loop: asyncio.AbstractEventLoop, context: dict[str, Value]) -> None:
            messages.append(str(context.get("message")))

        loop.set_exception_handler(report)
        closing = asyncio.create_task(context.__aexit__(None, None, None))
        try:
            await source.started.wait()
            for _ in range(3):
                closing.cancel()
                tick = loop.create_future()
                loop.call_soon(tick.set_result, None)
                await tick
                self.assertFalse(closing.done())
            source.gate.set()
            with self.assertRaises(RuntimeError) as raised:
                await closing
            self.assertIs(raised.exception, failure)
            del closing
            gc.collect()
            tick = loop.create_future()
            loop.call_soon(tick.set_result, None)
            await tick
            self.assertEqual(messages, [])
        finally:
            source.gate.set()
            loop.set_exception_handler(previous)

    async def test_preflights_all_secrets_when_a_later_http_source_is_unavailable(self) -> None:
        """Given an unavailable later secret; When entering; Then create no earlier adapter."""
        factory = RecordingSourceFactory()
        registry = builtin_registry()
        registry.register("sources", "recording", factory)
        parsed = source_configuration([
            {"id": "first", "plugin": "recording"}, http_config(),
        ], registry)
        with (
            patch("relay_engine.application.source_runtime.source_registry", return_value=registry),
            self.assertRaises(ConfigurationError),
        ):
            async with open_source_runtime(parsed, secrets=RecordingSecrets()):
                self.fail("missing secret reached caller")
        self.assertEqual(factory.sources, [])

    def test_keeps_schema_defaults_when_runtime_registry_is_built(self) -> None:
        """Given the default registry; When preparing lookup; Then leave HTTP metadata cold."""
        registry = source_registry(discover=False)
        self.assertTrue(registry.get("sources", "http_json_poll").schema_only)
        self.assertIsNone(registry.get("sources", "http_json_poll").factory)
