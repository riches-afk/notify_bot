import asyncio
from dataclasses import FrozenInstanceError
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from websockets.asyncio.server import ServerConnection

from relay_engine.application.websocket_factory import WsJsonFactory
from relay_engine.contracts.plugins import PluginFactory, SourcePluginCapabilities
from relay_engine.contracts.source import StreamingSource
from relay_engine.contracts.streaming import StreamingPolicyProvider
from relay_engine.domain.models import JsonContent, TextContent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.streaming import FrameRejectionReason, StreamPolicy
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.infrastructure.plugin_schemas import WebSocketOptions
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.sources.ws_fixture import wss_server


class WebsocketFactoryTests(IsolatedAsyncioTestCase):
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
