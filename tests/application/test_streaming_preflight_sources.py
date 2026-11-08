import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.streaming import open_streaming
from relay_engine.application.streaming_source_runtime import open_streaming_source_runtime
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.inbox import ContentWindowDedup
from relay_engine.domain.streaming import StreamPolicy
from relay_engine.infrastructure.config_schema import DedupConfig
from relay_engine.infrastructure.plugin_schemas import WebSocketOptions
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.application.streaming_fixture import ReplaySource, StreamFactory, StreamingFixture
from tests.application.ws_supervisor_fixture import batch


class StreamingSourcePreflightTests(StreamingFixture):
    async def test_uses_explicit_policy_when_stream_adapter_supports_replay(self) -> None:
        """Given explicit replay policy; When committing progress; Then advance its cursor."""
        self.iterator.steps.append(batch("replay", checkpoint="resume"))
        self.stream = ReplaySource(self.iterator)
        self.stream_factory.adapter = self.stream

        async with self.scope() as session:
            running = await self.start(session)
            try:
                await asyncio.wait_for(self.iterator.idle.wait(), 5)
                self.assertEqual(await session.repository.get_checkpoint("live"), "resume")
                self.assertEqual(session._supervisors[0]._binding.policy,
                                 StreamPolicy("checkpoint", 7))
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)

    async def test_keeps_content_window_when_mixed_sources_use_weak_dedup(self) -> None:
        """Given content-window Sources; When binding both modes; Then preserve the weak policy."""
        self.configure(tuple(source.model_copy(update={
            "dedup": DedupConfig(mode="content_window", window_seconds=19),
        }) for source in self.parsed.config.sources))

        async with open_streaming_source_runtime(
            self.parsed, secrets=self.secrets, reporter=self.stream_reports, registry=self.registry,
        ) as sources:
            self.assertEqual(sources.polling[0].binding.dedup_policy, ContentWindowDedup(19))
            self.assertEqual(sources.streaming[0].binding.dedup_policy, ContentWindowDedup(19))
            self.assertEqual(sources.streaming[0].binding.policy, StreamPolicy("none", 60))

    async def test_uses_fixed_error_when_source_plugin_is_unavailable(self) -> None:
        """Given a missing Source plugin; When entering; Then expose a fixed safe error path."""
        self.configure((self.parsed.config.sources[1].model_copy(update={
            "plugin": "private-plugin-value",
        }),))

        with self.assertRaises(ConfigurationError) as raised:
            async with self.scope():
                self.fail("unavailable Source must not yield")

        self.assertEqual(raised.exception.path, "sources.plugin")
        self.assertNotIn("private-plugin-value", str(raised.exception))
        self.assertFalse(self.path.exists())

    async def test_checks_supplied_secrets_when_custom_factory_uses_ws_schema(self) -> None:
        """Given custom WS and missing credentials; When entering; Then create no Sources."""
        factory = StreamFactory(self.stream, options_schema=WebSocketOptions)
        self.registry.register("sources", "ws_json", factory)
        source = self.parsed.config.sources[1].model_copy(update={
            "plugin": "ws_json", "options": {"url": "wss://unused.invalid", "content_path": "body",
                "content_kind": "text", "external_id_path": "id",
                "headers": {"Authorization": "${ENV:WS_AUTH}"}},
        })
        self.configure((self.parsed.config.sources[0], source))

        with self.assertRaises(ConfigurationError):
            async with open_streaming(
                self.settings, parsed=self.parsed, secrets=RecordingSecrets(),
                reporter=self.reports, stream_reporter=self.stream_reports, registry=self.registry,
            ):
                self.fail("missing custom Source credential must not yield")

        self.assertEqual(factory.calls, 0)
        self.assertEqual(self.sources.sources, [])
        self.assertFalse(self.path.exists())

    async def test_preserves_factory_error_when_partial_source_cleanup_fails(self) -> None:
        """Given later creation and earlier cleanup defects; When opening; Then retain creation."""
        failure = LookupError("creation failure")
        self.stream_factory.failure = failure
        from tests.application.polling_fixture import LocalSource

        async def close(source: LocalSource) -> None:
            source.closed = True
            raise RuntimeError("cleanup")

        with patch.object(LocalSource, "aclose", close), self.assertRaises(LookupError) as raised:
            async with self.scope():
                self.fail("failed creation must not yield")

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertFalse(self.path.exists())

    async def test_rejects_references_when_original_graph_has_an_unknown_source(self) -> None:
        """Given invalid unsliced route references; When entering; Then reject before factories."""
        config = self.parsed.config
        config = config.model_copy(update={"routes": (config.routes[0].model_copy(update={
            "source_ids": ("unknown",),
        }),)})
        self.parsed = replace(self.parsed, config=config)

        with self.assertRaises(ConfigurationError):
            async with self.scope():
                self.fail("invalid original references must not yield")

        self.assertEqual(self.stream_factory.calls, 0)
        self.assertEqual(self.sources.sources, [])
        self.assertFalse(self.path.exists())
