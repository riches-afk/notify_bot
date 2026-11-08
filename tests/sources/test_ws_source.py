import asyncio
import ssl
from http import HTTPStatus
from unittest import IsolatedAsyncioTestCase

from websockets.asyncio.server import ServerConnection
from websockets.http11 import Request, Response

from relay_engine.contracts.streaming import ClosableSourceIterator
from relay_engine.domain.models import JsonContent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.streaming import FrameRejectionReason, StreamPolicy
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.sources.ws_fixture import wss_server
from tests.sources.ws_source_fixture import source_for


class WsSourceTests(IsolatedAsyncioTestCase):
    async def test_streams_one_attempt_when_peer_closes_normally(self) -> None:
        """Given verified WSS; When iterating twice; Then each opens once without resume."""
        connections: list[ServerConnection] = []

        async def handler(connection: ServerConnection) -> None:
            connections.append(connection)
            await connection.send('{"payload":{"ok":true}}')
            await connection.close()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server)
            try:
                for _ in range(2):
                    iterator = source.stream({"ignored": "checkpoint"})
                    self.assertIsInstance(iterator, ClosableSourceIterator)
                    batches = [batch async for batch in iterator]
                    self.assertEqual(len(batches), 1)
                    self.assertEqual(batches[0].events[0].content, JsonContent(value={"ok": True}))
                    self.assertFalse(batches[0].has_checkpoint)
                    self.assertIsNone(batches[0].checkpoint)
                self.assertEqual(len(connections), 2)
                self.assertEqual(source.streaming_policy, StreamPolicy("none", 60))
            finally:
                await source.aclose()

    async def test_rotates_authentication_when_new_attempt_is_explicit(self) -> None:
        """Given rotating secrets; When reopening; Then send fresh auth and one subscription."""
        received: list[tuple[str, str, str | bytes]] = []
        extra: list[str | bytes] = []
        finished: asyncio.Queue[None] = asyncio.Queue(maxsize=1)

        async def handler(connection: ServerConnection) -> None:
            assert connection.request is not None
            received.append((connection.request.headers["X-Invented-Credential"],
                             connection.request.headers["Sec-WebSocket-Protocol"],
                             await connection.recv()))
            await connection.send('{"payload":null}')
            async for message in connection:
                extra.append(message)
            finished.put_nowait(None)

        async with asyncio.timeout(5), wss_server(handler) as server:
            secrets = RecordingSecrets({"AUTH": "first"})
            source = WsJsonSource(
                WebSocketExecutionSettings(
                    server.url, "payload", "json", subprotocols=("updates.v1",),
                    secret_headers=(("X-Invented-Credential", "AUTH"),),
                    subscription_json={"z": [1], "a": "value"},
                ), secrets, on_rejected=lambda reason: None, ssl_context=server.ssl_context,
            )
            self.assertEqual(secrets.lookups, [])
            try:
                for value in ("first", "second"):
                    secrets.values["AUTH"] = value
                    iterator = source.stream(None)
                    await anext(iterator)
                    await iterator.aclose()
                    await finished.get()
                self.assertEqual(received, [
                    (value, "updates.v1", '{"a":"value","z":[1]}')
                    for value in ("first", "second")
                ])
                self.assertEqual(secrets.lookups, ["AUTH", "AUTH"])
                self.assertEqual(extra, [])
            finally:
                await source.aclose()

    async def test_skips_invalid_messages_when_valid_message_follows(self) -> None:
        """Given invalid messages; When valid data follows; Then reject once per bad message."""
        async def handler(connection: ServerConnection) -> None:
            for message in (b"\xff", "{broken", '{}', '{"payload":"' + "x" * 200 + '"}',
                            '{"payload":"valid"}'):
                await connection.send(message)

        rejected: list[FrameRejectionReason] = []
        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", max_event_bytes=160,
            ), rejected)
            try:
                batches = [batch async for batch in source.stream(None)]
                self.assertEqual(rejected, ["decode", "decode", "mapping", "limit"])
                self.assertEqual([batch.events[0].content for batch in batches],
                                 [JsonContent(value="valid")])
            finally:
                await source.aclose()

    async def test_fails_transport_when_message_exceeds_recv_limit(self) -> None:
        """Given an oversized message; When SDK bounds receive; Then fail rather than skip."""
        async def handler(connection: ServerConnection) -> None:
            await connection.send("x" * 257)
            await connection.wait_closed()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", max_message_bytes=256,
            ))
            try:
                with self.assertRaises(SourceError) as raised:
                    await anext(source.stream(None))
                self.assertEqual(raised.exception.code, "request")
            finally:
                await source.aclose()

    async def test_rejects_tls_when_trust_or_hostname_is_wrong(self) -> None:
        """Given verified TLS requirements; When trust or SAN mismatches; Then no handler runs."""
        entered = asyncio.Event()

        async def handler(connection: ServerConnection) -> None:
            entered.set()

        async with asyncio.timeout(5), wss_server(handler) as server:
            for url, context in (
                (server.url, None),
                (server.url.replace("127.0.0.1", "localhost"), server.ssl_context),
            ):
                source = WsJsonSource(WebSocketExecutionSettings(url, "payload", "json"),
                                      RecordingSecrets(), on_rejected=lambda reason: None,
                                      ssl_context=context)
                try:
                    with self.assertRaises(SourceError) as failure:
                        await anext(source.stream(None))
                    self.assertEqual(failure.exception.code, "request")
                    self.assertFalse(entered.is_set())
                finally:
                    await source.aclose()
            self.assertEqual(server.ssl_context.verify_mode, ssl.CERT_REQUIRED)

    async def test_fails_safely_when_handshake_is_denied(self) -> None:
        """Given a denial containing private text; When opening; Then expose only response code."""
        def deny(connection: ServerConnection, request: Request) -> Response:
            return connection.respond(HTTPStatus.UNAUTHORIZED, "private-denial")

        async with asyncio.timeout(5), wss_server(
            ServerConnection.wait_closed, process_request=deny,
        ) as server:
            source = source_for(server)
            try:
                with self.assertRaises(SourceError) as failure:
                    await anext(source.stream(None))
                self.assertEqual(str(failure.exception), "response")
                self.assertTrue(failure.exception.__suppress_context__)
            finally:
                await source.aclose()

    async def test_times_out_when_handshake_does_not_finish(self) -> None:
        """Given a gated handshake; When its budget expires; Then close the opening transport."""
        async def gate(connection: ServerConnection, request: Request) -> None:
            await server.release.wait()

        async with asyncio.timeout(5), wss_server(
            ServerConnection.wait_closed, process_request=gate,
        ) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", connect_timeout_seconds=0.05,
            ))
            try:
                with self.assertRaises(SourceError) as failure:
                    await anext(source.stream(None))
                self.assertEqual(failure.exception.code, "request")
            finally:
                await source.aclose()
                server.release.set()

    async def test_keeps_idle_stream_when_connect_budget_has_elapsed(self) -> None:
        """Given healthy idle WSS; When exceeding connect timeout; Then receive later data."""
        async def handler(connection: ServerConnection) -> None:
            await asyncio.wait_for(server.release.wait(), 0.15)
            await connection.send('{"payload":"later"}')

        async def release_later() -> None:
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(asyncio.Event().wait(), 0.1)
            server.release.set()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", connect_timeout_seconds=0.05,
                heartbeat_seconds=0.02,
            ))
            releasing = asyncio.create_task(release_later())
            try:
                batch = await anext(source.stream(None))
                self.assertEqual(batch.events[0].content, JsonContent(value="later"))
            finally:
                await source.aclose()
                await releasing
