import asyncio
from dataclasses import FrozenInstanceError
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from websockets.asyncio.server import ServerConnection

from relay_engine.application.websocket_factory import WsJsonFactory
from relay_engine.contracts.plugins import PluginFactory, SourcePluginCapabilities
from relay_engine.contracts.source import StreamingSource
from relay_engine.contracts.streaming import StreamingPolicyProvider
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import JsonContent, TextContent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.streaming import FrameRejectionReason, StreamPolicy
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.plugin_schemas import WebSocketOptions
from relay_engine.infrastructure.registry import builtin_registry
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.sources.ws_fixture import wss_server
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class WebsocketFactoryTests(IsolatedAsyncioTestCase):
    async def test_preserves_reconnect_cap_when_parsed_options_are_bound_by_factory(self) -> None:
        """Given YAML caps or omission; When binding settings and source; Then retain the cap."""
        text = MINIMAL.replace("plugin: http_json_poll", "plugin: ws_json").replace(
            "https://", "wss://",
        )
        factory = WsJsonFactory(RecordingSecrets(), lambda reason: None)

        for cap in (None, 1, 17, 60, 61, 120, 180):
            with self.subTest(cap=cap):
                configured = text if cap is None else text.replace(
                    "content_kind: json",
                    f"content_kind: json\n      reconnect_max_seconds: {cap}", 1,
                )
                parsed = parse_configuration(configured, builtin_registry(), ENVIRONMENT)
                options = WebSocketOptions.model_validate(parsed.config.sources[0].options)
                settings = factory.execution_settings(options)
                source = factory.create(options)
                try:
                    expected = 60 if cap is None else cap
                    self.assertEqual(settings.reconnect_max_seconds, expected)
                    assert isinstance(source, StreamingPolicyProvider)
                    self.assertEqual(source.streaming_policy.reconnect_max_seconds, expected)
                finally:
                    await source.aclose()

    async def test_rejects_reconnect_cap_when_yaml_value_is_nonpositive_or_noninteger(self) -> None:
        """Given invalid YAML caps; When parsing; Then reject the reconnect option."""
        text = MINIMAL.replace("plugin: http_json_poll", "plugin: ws_json").replace(
            "https://", "wss://",
        )

        for cap in ("0", "-1", "1.5", "invalid"):
            configured = text.replace(
                "content_kind: json", f"content_kind: json\n      reconnect_max_seconds: {cap}", 1,
            )
            with self.subTest(cap=cap), self.assertRaises(ConfigurationError) as failure:
                parse_configuration(configured, builtin_registry(), ENVIRONMENT)

            self.assertEqual(failure.exception.path, "sources.0.options.reconnect_max_seconds")

    async def test_keeps_construction_cold_when_executable_factory_is_used(self) -> None:
        """Given schema options; When constructing; Then stay cold and preserve wire bytes."""
        options = WebSocketOptions(
            url="wss://unused.invalid/stream", content_path="payload", content_kind="json",
            headers={"Accept": "application/json", "X-Invented-Auth": "${ENV:AUTH}"},
            subprotocols=("updates",), subscription_json={"subscribe": ["updates"]},
            external_id_path="id", connect_timeout_seconds=7, heartbeat_seconds=9,
            reconnect_max_seconds=11,
        )
        original = options.model_dump_json()
        secrets = RecordingSecrets()
        factory = WsJsonFactory(secrets, lambda reason: None,
                                max_event_bytes=1000, max_message_bytes=2000)
        with patch("relay_engine.sources.ws_connection.connect",
                   side_effect=AssertionError("connector allocated")):
            settings = factory.execution_settings(options)
            source = factory.create(options)
            await source.aclose()
        self.assertEqual(options.model_dump_json(), original)
        self.assertEqual(secrets.lookups, [])
        self.assertEqual(settings, WebSocketExecutionSettings(
            options.url, "payload", "json", literal_headers=(("Accept", "application/json"),),
            secret_headers=(("X-Invented-Auth", "AUTH"),), subprotocols=("updates",),
            subscription_json={"subscribe": ["updates"]}, external_id_path="id",
            connect_timeout_seconds=7, heartbeat_seconds=9, reconnect_max_seconds=11,
            max_event_bytes=1000, max_message_bytes=2000,
        ))
        self.assertIsInstance(factory, PluginFactory)
        self.assertIsInstance(source, StreamingSource)
        self.assertIsInstance(source, StreamingPolicyProvider)
        self.assertEqual(factory.api_version, 1)
        self.assertEqual(factory.distribution_version, "0.1.0")
        self.assertIs(factory.options_schema, WebSocketOptions)
        self.assertEqual(factory.capabilities,
                         SourcePluginCapabilities(frozenset({"text", "json"})))
        field_name = "max_event_bytes"
        with self.assertRaises(FrozenInstanceError):
            setattr(factory, field_name, 1)

    async def test_owns_subscription_when_original_options_are_mutated(self) -> None:
        """Given per-test CA trust; When originals mutate; Then the wire sends owned data."""
        received: list[str | bytes] = []

        async def handler(connection: ServerConnection) -> None:
            received.append(await connection.recv())
            await connection.send('{"payload":"ready"}')

        async with asyncio.timeout(5), wss_server(handler) as server:
            self.enterContext(patch.dict(
                "os.environ", SSL_CERT_FILE=str(server.certificate_path),
            ))
            options = WebSocketOptions(url=server.url, content_path="payload", content_kind="text",
                                       subscription_json={"topics": ["original"]})
            factory = WsJsonFactory(RecordingSecrets(), lambda reason: None)
            settings = factory.execution_settings(options)
            source = factory.create(options)
            assert isinstance(options.subscription_json, dict)
            options.subscription_json["topics"] = ["mutated"]
            assert isinstance(settings.subscription_json, dict)
            settings.subscription_json["topics"] = ["also-mutated"]
            try:
                batches = [batch async for batch in source.stream(None)]
                self.assertEqual(batches[0].events[0].content, TextContent(text="ready"))
                self.assertEqual(received, ['{"topics":["original"]}'])
            finally:
                await source.aclose()

    async def test_reports_rejection_when_created_source_reads_real_wss(self) -> None:
        """Given per-test CA trust; When bad then good WSS data arrives; Then bind its reporter."""
        async def handler(connection: ServerConnection) -> None:
            await connection.send("{invalid")
            await connection.send('{"payload":null}')

        rejected: list[FrameRejectionReason] = []
        async with asyncio.timeout(5), wss_server(handler) as server:
            self.enterContext(patch.dict(
                "os.environ", SSL_CERT_FILE=str(server.certificate_path),
            ))
            source = WsJsonFactory(RecordingSecrets(), rejected.append).create(WebSocketOptions(
                url=server.url, content_path="payload", content_kind="json",
                reconnect_max_seconds=17,
            ))
            try:
                batches = [batch async for batch in source.stream({"ignored": 1})]
                self.assertEqual(batches[0].events[0].content, JsonContent(value=None))
                self.assertEqual(rejected, ["decode"])
                assert isinstance(source, StreamingPolicyProvider)
                self.assertEqual(source.streaming_policy, StreamPolicy("none", 17))
            finally:
                await source.aclose()

    async def test_preflights_sdk_syntax_when_schema_allows_bad_subprotocol(self) -> None:
        """Given invalid token syntax; When creating; Then reject cold and safely."""
        options = WebSocketOptions(url="wss://unused.invalid", content_path="payload",
                                   content_kind="json", subprotocols=("bad token",))
        secrets = RecordingSecrets()
        with self.assertRaises(SourceError) as failure:
            WsJsonFactory(secrets, lambda reason: None).create(options)
        self.assertEqual(failure.exception.code, "response")
        self.assertEqual(secrets.lookups, [])
