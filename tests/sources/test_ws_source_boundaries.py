import asyncio
import ssl
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from websockets.asyncio.client import ClientConnection
from websockets.asyncio.server import ServerConnection

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.streaming import FrameRejectionReason
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.sources.ws_fixture import wss_server
from tests.sources.ws_source_fixture import source_for


class WsSourceBoundaryTests(IsolatedAsyncioTestCase):
    async def test_raises_fatal_error_when_rejection_callback_raises_source_error(self) -> None:
        """Given a callback SourceError; When a bad frame arrives; Then fail safely and drain."""
        rejected: list[FrameRejectionReason] = []
        connections: list[ServerConnection] = []
        error = SourceError("request")
        before = asyncio.all_tasks()

        def reject(reason: FrameRejectionReason) -> None:
            rejected.append(reason)
            raise error

        async def handler(connection: ServerConnection) -> None:
            connections.append(connection)
            await connection.send("{invalid")
            await connection.wait_closed()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = WsJsonSource(WebSocketExecutionSettings(server.url, "payload", "json"),
                                  RecordingSecrets(), on_rejected=reject,
                                  ssl_context=server.ssl_context)
            try:
                with self.assertRaises(ValueConstraintError) as failure:
                    await anext(source.stream(None))
                self.assertNotIsInstance(failure.exception, SourceError)
                self.assertEqual(str(failure.exception), "WebSocket rejection callback failed")
                self.assertTrue(failure.exception.__suppress_context__)
                self.assertIsNone(failure.exception.__cause__)
                self.assertEqual(rejected, ["decode"])
                self.assertIsNotNone(connections[0].close_code)
                self.assertEqual(asyncio.all_tasks(), before)
            finally:
                await source.aclose()
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_rejects_unsafe_urls_when_constructed_without_io(self) -> None:
        """Given unsafe URL inputs; When constructing; Then reject without resolving secrets."""
        for url in ("ws://unused.invalid", "wss://unused.invalid/?token=private",
                    "wss://user:private@unused.invalid", "wss://unused.invalid/#private",
                    "wss://unused.invalid:0", "wss://unused.invalid:invalid", "wss://bad host"):
            secrets = RecordingSecrets()
            with (patch("relay_engine.sources.ws_connection.connect",
                        side_effect=AssertionError("I/O attempted")),
                  self.assertRaises(SourceError) as failure):
                WsJsonSource(WebSocketExecutionSettings(url, "payload", "json"), secrets,
                             on_rejected=lambda reason: None)
            self.assertEqual(failure.exception.code, "response")
            self.assertEqual(secrets.lookups, [])

    async def test_rejects_object_path_syntax_when_constructed(self) -> None:
        """Given unsupported paths; When constructing; Then reject instead of evaluating them."""
        settings = WebSocketExecutionSettings("wss://unused.invalid", "payload", "json")
        for invalid in (replace(settings, content_path="items[0]"),
                        replace(settings, external_id_path="a..id")):
            with self.assertRaises(SourceError) as failure:
                WsJsonSource(invalid, RecordingSecrets(), on_rejected=lambda reason: None)
            self.assertEqual(failure.exception.code, "mapping")

    async def test_rejects_invalid_subscription_when_json_is_not_canonicalizable(self) -> None:
        """Given nonfinite or invalid Unicode JSON; When constructing; Then reject safely."""
        invalid_values: tuple[JsonValue, ...] = (float("nan"), float("inf"), "\ud800")
        for value in invalid_values:
            with self.assertRaises(SourceError) as failure:
                WsJsonSource(WebSocketExecutionSettings(
                    "wss://unused.invalid", "payload", "json", subscription_json=value,
                ), RecordingSecrets(), on_rejected=lambda reason: None)
            self.assertEqual(failure.exception.code, "response")

    async def test_rejects_insecure_tls_context_when_constructed(self) -> None:
        """Given disabled certificate verification; When constructing; Then never weaken TLS."""
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with self.assertRaises(SourceError):
            WsJsonSource(WebSocketExecutionSettings("wss://unused.invalid", "payload", "json"),
                         RecordingSecrets(), on_rejected=lambda reason: None, ssl_context=context)

    async def test_pins_default_origin_when_connector_is_created(self) -> None:
        """Given an omitted port; When opening; Then pin host and effective port 443."""
        source = WsJsonSource(WebSocketExecutionSettings(
            "wss://unused.invalid/stream", "payload", "json", heartbeat_seconds=3,
        ), RecordingSecrets(), on_rejected=lambda reason: None)
        try:
            with (patch("relay_engine.sources.ws_connection.connect", side_effect=ValueError(
                "private-connector-rejection",
            )) as connector, self.assertRaises(SourceError) as failure):
                await anext(source.stream(None))
            self.assertEqual(failure.exception.code, "response")
            kwargs = connector.call_args.kwargs
            self.assertEqual((kwargs["host"], kwargs["port"]), ("unused.invalid", 443))
            self.assertIsNone(kwargs["proxy"])
            self.assertIsNone(kwargs["compression"])
            self.assertEqual((kwargs["max_queue"], kwargs["max_size"], kwargs["write_limit"]),
                             (1, 1_048_576, 32768))
            self.assertEqual((kwargs["ping_interval"], kwargs["ping_timeout"]), (3, 3))
            self.assertEqual((kwargs["open_timeout"], kwargs["close_timeout"]), (10, 5))
            self.assertFalse(kwargs["logger"].propagate)
        finally:
            await source.aclose()

    async def test_normalizes_subscription_failure_when_sdk_send_sees_normal_close(self) -> None:
        """Given close before subscription send; When sending; Then expose a safe request error."""
        send = ClientConnection.send

        async def send_after_close(connection: ClientConnection, message: str) -> None:
            await connection.close(1000, "private-close-before-send")
            await send(connection, message)

        async with asyncio.timeout(5), wss_server(ServerConnection.wait_closed) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", subscription_json={"subscribe": True},
            ))
            try:
                with (patch.object(ClientConnection, "send", send_after_close),
                      self.assertRaises(SourceError) as failure):
                    await anext(source.stream(None))
                self.assertEqual(failure.exception.code, "request")
                self.assertTrue(failure.exception.__suppress_context__)
            finally:
                await source.aclose()

    async def test_propagates_connector_defects_when_they_are_not_protocol_failures(self) -> None:
        """Given programming defects in connect; When opening; Then retain their identities."""
        for defect in (TypeError("connector bug"), RuntimeError("connector bug")):
            source = WsJsonSource(WebSocketExecutionSettings(
                "wss://unused.invalid", "payload", "json",
            ), RecordingSecrets(), on_rejected=lambda reason: None)
            try:
                with (patch("relay_engine.sources.ws_connection.connect", side_effect=defect),
                      self.assertRaises(type(defect)) as failure):
                    await anext(source.stream(None))
                self.assertIs(failure.exception, defect)
            finally:
                await source.aclose()

    async def test_closes_on_event_error_when_cleanup_has_no_network_exception(self) -> None:
        """Given a reporter defect; When cleanup raises OSError; Then preserve the first object."""
        primary = RuntimeError("reporter-defect")
        close = ClientConnection.close

        async def fail_close(connection: ClientConnection) -> None:
            await close(connection)
            raise OSError("private-network-cleanup")

        def reject(reason: str) -> None:
            raise primary

        async def handler(connection: ServerConnection) -> None:
            await connection.send("invalid")
            await connection.wait_closed()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = WsJsonSource(WebSocketExecutionSettings(server.url, "payload", "json"),
                                  RecordingSecrets(), on_rejected=reject,
                                  ssl_context=server.ssl_context)
            try:
                with (patch.object(ClientConnection, "close", fail_close),
                      self.assertRaises(RuntimeError) as failure):
                    await anext(source.stream(None))
                self.assertIs(failure.exception, primary)
            finally:
                await source.aclose()
