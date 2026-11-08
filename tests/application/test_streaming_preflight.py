import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import JsonValue
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.config_schema import ProcessorConfig, StrictModel
from relay_engine.infrastructure.plugin_schemas import WebSocketOptions
from relay_engine.infrastructure.registry import (
    PluginLocation,
    PluginMetadata,
    SchemaDescriptor,
    builtin_registry,
)
from tests.application.dispatcher_fixture import DispatchClient, dispatch_snapshot
from tests.application.polling_fixture import LocalSource
from tests.application.streaming_fixture import StreamFactory, StreamingFixture
from tests.application.ws_supervisor_fixture import StreamSource


class CloseOnly:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class BothModes(LocalSource, StreamSource):
    def __init__(self) -> None:
        LocalSource.__init__(self)
        StreamSource.__init__(self)


class StreamingPreflightTests(StreamingFixture):
    async def test_keeps_entry_cold_when_mixed_sources_are_preflighted(self) -> None:
        """Given mixed Sources; When entering; Then persist only the original snapshot."""
        before = asyncio.all_tasks()

        async with self.scope() as session:
            self.assertEqual(asyncio.all_tasks(), before)
            self.assertEqual(await session.repository.load_snapshot(
                self.parsed.snapshot.config_hash,
            ), self.parsed.snapshot)
            self.assertEqual(await session.repository.count_backlog(), 0)
            self.assertEqual(self.stream.checkpoints, [])
            self.assertEqual(self.sources.sources[0].checkpoints, [])
            self.assertEqual(len(self.scheduler.jobs), 1)
            self.assertFalse(self.scheduler.started.is_set())
            self.assertEqual(self.clients.clients[0].sent, [])

        self.assertTrue(self.stream.closed)
        self.assertTrue(self.sources.sources[0].closed)

    async def test_closes_adapter_when_neither_or_both_modes_are_implemented(self) -> None:
        """Given ambiguous or missing execution modes; When opening; Then close before rejection."""
        for adapter in (CloseOnly(), BothModes()):
            with self.subTest(adapter=type(adapter).__name__):
                self.stream_factory.adapter = adapter
                with self.assertRaises(ConfigurationError):
                    async with self.scope():
                        self.fail("invalid adapter must not yield")

                self.assertTrue(adapter.closed)
                self.assertFalse(self.path.exists())
        self.assertTrue(all(source.closed for source in self.sources.sources))

    async def test_rejects_reserved_ws_mode_when_factory_returns_polling(self) -> None:
        """Given executable ws_json metadata; When its adapter polls; Then reject it cold."""
        adapter = LocalSource()
        factory = StreamFactory(adapter, options_schema=WebSocketOptions)
        self.registry.register("sources", "ws_json", factory)
        source = self.parsed.config.sources[1].model_copy(update={
            "plugin": "ws_json", "options": {"url": "wss://unused.invalid", "content_path": "body",
                                              "content_kind": "text", "external_id_path": "id"},
        })
        self.configure((source,))

        with self.assertRaises(ConfigurationError):
            async with self.scope():
                self.fail("reserved ws_json must stream")

        self.assertTrue(adapter.closed)
        self.assertFalse(self.path.exists())

    async def test_drains_prior_sources_when_later_creation_fails(self) -> None:
        """Given a later factory defect; When creating Sources; Then drain earlier owners."""
        failure = LookupError("factory defect")
        self.stream_factory.failure = failure

        with self.assertRaises(LookupError) as raised:
            async with self.scope():
                self.fail("failed factory must not yield")

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertFalse(self.path.exists())

    async def test_rejects_schema_only_when_supplied_registry_is_not_executable(self) -> None:
        """Given a schema-only Source; When using a supplied Registry; Then reject before SQLite."""
        descriptor = builtin_registry().get("sources", "ws_json")
        self.registry.register_schema(SchemaDescriptor(
            PluginLocation("sources", "ws_json"), PluginMetadata(
                1, "test", descriptor.options_schema, descriptor.capabilities,
            ),
        ))
        self.configure((self.parsed.config.sources[1].model_copy(update={
            "plugin": "ws_json",
        }),))

        with self.assertRaises(ConfigurationError):
            async with self.scope():
                self.fail("schema-only source must not execute")

        self.assertFalse(self.path.exists())

    async def test_closes_clients_before_sources_when_processor_is_not_executable(self) -> None:
        """Given an unavailable Processor; When compiling; Then unwind owners in reverse."""
        config = self.parsed.config
        config = config.model_copy(update={"routes": (config.routes[0].model_copy(update={
            "processors": (ProcessorConfig(plugin="missing"),),
        }),)})
        self.parsed = replace(self.parsed, config=config, snapshot=dispatch_snapshot(config))
        closed: list[str] = []
        source_close, client_close = StreamSource.aclose, DispatchClient.aclose

        async def close_source(source: StreamSource) -> None:
            closed.append("stream")
            await source_close(source)

        async def close_client(client: DispatchClient) -> None:
            closed.append("client")
            await client_close(client)

        with (patch.object(StreamSource, "aclose", close_source),
              patch.object(DispatchClient, "aclose", close_client),
              self.assertRaises(RoutingError)):
            async with self.scope():
                self.fail("missing Processor must not yield")

        self.assertEqual(closed, ["client", "stream"])
        self.assertFalse(self.path.exists())

    async def test_preserves_destination_error_when_cleanup_also_fails(self) -> None:
        """Given destination and cleanup defects; When preflighting; Then retain the primary."""
        failure = SendError("permanent", code="secret_missing")

        async def invalid(client: DispatchClient, destination: dict[str, JsonValue]) -> None:
            raise failure

        async def close(source: StreamSource) -> None:
            source.closed = True
            raise RuntimeError("cleanup defect")

        with (patch.object(DispatchClient, "validate_destination", invalid),
              patch.object(StreamSource, "aclose", close), self.assertRaises(SendError) as raised):
            async with self.scope():
                self.fail("invalid destination must not yield")

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.stream.closed)
        self.assertFalse(self.path.exists())

    async def test_rejects_snapshot_when_bytes_or_current_graph_are_invalid(self) -> None:
        """Given forged bytes or stale configuration; When entering; Then never create SQLite."""
        original = self.parsed
        for parsed in (replace(original, snapshot=RoutingSnapshot(
            original.snapshot.config_hash, "{}",
        )), replace(original, config=original.config.model_copy(update={"routes": ()}))):
            self.parsed = parsed
            with self.subTest(parsed=parsed), self.assertRaises((ConfigurationError, RoutingError)):
                async with self.scope():
                    self.fail("invalid snapshot must not yield")

            self.assertFalse(self.path.exists())

    async def test_ignores_disabled_ws_when_its_factory_is_unavailable(self) -> None:
        """Given a disabled ws_json Source; When entering; Then skip its credentials and adapter."""
        source = self.parsed.config.sources[1].model_copy(update={
            "plugin": "ws_json", "enabled": False,
        })
        self.configure((source,))

        async with self.scope():
            self.assertEqual(self.stream_factory.calls, 0)
            self.assertEqual(self.scheduler.jobs, [])

    async def test_rejects_invalid_options_when_trusted_schema_disallows_fields(self) -> None:
        """Given mutable malformed Source options; When opening; Then return a fixed safe error."""
        self.stream_factory.options_schema = StrictModel
        source = self.parsed.config.sources[1]
        self.configure((source.model_copy(update={"options": {"private-value": "secret"}}),))

        with self.assertRaises(ConfigurationError) as raised:
            async with self.scope():
                self.fail("invalid options must not yield")

        self.assertNotIn("secret", str(raised.exception))
        self.assertEqual(self.stream_factory.calls, 0)
        self.assertFalse(self.path.exists())
