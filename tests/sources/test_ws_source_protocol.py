import asyncio
import logging
import traceback
from unittest import IsolatedAsyncioTestCase

from websockets.asyncio.server import ServerConnection
from websockets.http11 import Request

from relay_engine.domain.models import MAX_EVENT_BYTES, JsonContent, SourceEvent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.streaming import FrameRejectionReason
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.sources.ws_fixture import wss_server
from tests.sources.ws_source_fixture import source_for, stalled_subscription, turn


class WsSourceProtocolTests(IsolatedAsyncioTestCase):
    async def test_bounds_subscription_when_peer_transport_stops_reading(self) -> None:
        """Given blocked wire writes; When subscription times out; Then drain the attempt."""
        before = asyncio.all_tasks()
        async with asyncio.timeout(5), wss_server(ServerConnection.wait_closed) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", subscription_json={"subscribe": True},
                connect_timeout_seconds=0.08, close_timeout_seconds=0.03,
            ))
            try:
                started = asyncio.get_running_loop().time()
                with stalled_subscription(), self.assertRaises(SourceError) as failure:
                    await anext(source.stream(None))
                self.assertLess(asyncio.get_running_loop().time() - started, 0.4)
                self.assertEqual(failure.exception.code, "request")
                self.assertIsInstance(failure.exception.__context__, TimeoutError)
            finally:
                await source.aclose()
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_fails_safely_when_peer_rejects_subscription(self) -> None:
        """Given a rejected subscription; When reading its close; Then omit the private reason."""
        async def handler(connection: ServerConnection) -> None:
            await connection.recv()
            await connection.close(1008, "private-close-sentinel")

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", subscription_json={"subscribe": True},
            ))
            try:
                with self.assertRaises(SourceError) as failure:
                    await anext(source.stream(None))
                self.assertEqual(failure.exception.code, "request")
                self.assertNotIn("private-close-sentinel",
                                 "".join(traceback.format_exception(failure.exception)))
            finally:
                await source.aclose()

    async def test_drains_subscription_when_cancelled_repeatedly(self) -> None:
        """Given backpressured subscription; When cancelling repeatedly; Then settle all tasks."""
        before = asyncio.all_tasks()
        async with asyncio.timeout(5), wss_server(ServerConnection.wait_closed) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", subscription_json={"subscribe": True},
                close_timeout_seconds=0.03,
            ))
            with stalled_subscription() as gate:
                pending = asyncio.create_task(anext(source.stream(None)))
                try:
                    await gate.entered.wait()
                    for _ in range(3):
                        pending.cancel()
                        await turn()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending
                finally:
                    await asyncio.gather(pending, return_exceptions=True)
                    await source.aclose()
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_owns_handshake_when_source_closes_pending_attempt(self) -> None:
        """Given a gated handshake; When closing the source; Then settle the opening operation."""
        entered = asyncio.Event()

        async def gate(connection: ServerConnection, request: Request) -> None:
            entered.set()
            await server.release.wait()

        before = asyncio.all_tasks()
        async with asyncio.timeout(5), wss_server(
            ServerConnection.wait_closed, process_request=gate,
        ) as server:
            source = source_for(server)
            pending = asyncio.create_task(anext(source.stream(None)))
            try:
                await entered.wait()
                await source.aclose()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
            finally:
                server.release.set()
                await asyncio.gather(pending, return_exceptions=True)
                await source.aclose()
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_enforces_final_event_cap_when_wire_message_fits(self) -> None:
        """Given an exact final cap and one byte overflow; When mapping; Then skip only overflow."""
        overhead = len(SourceEvent(content=JsonContent(value="")).model_dump_json().encode())
        payload = "x" * (MAX_EVENT_BYTES - overhead)
        rejected: list[FrameRejectionReason] = []

        async def handler(connection: ServerConnection) -> None:
            await connection.send('{"payload":"' + payload + 'x"}')
            await connection.send('{"payload":"' + payload + '"}')

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server, rejected=rejected)
            try:
                batches = [batch async for batch in source.stream(None)]
                self.assertEqual(rejected, ["limit"])
                self.assertEqual(len(batches), 1)
                self.assertEqual(len(batches[0].events[0].model_dump_json().encode()),
                                 MAX_EVENT_BYTES)
            finally:
                await source.aclose()

    async def test_preserves_outside_logs_when_owned_stream_is_paused_at_yield(self) -> None:
        """Given private wire data and root DEBUG; When paused; Then only outside markers escape."""
        received: list[str | bytes] = []

        async def handler(connection: ServerConnection) -> None:
            async for message in connection:
                received.append(message)
                if len(received) == 1:
                    await connection.send("{private-invalid-sentinel")
                    await connection.send('{"payload":"private-payload-sentinel"}')

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = WsJsonSource(WebSocketExecutionSettings(
                server.url, "payload", "json", subscription_json={"a": "private-sub-sentinel"},
                secret_headers=(("X-Api-Key", "AUTH"),),
            ), RecordingSecrets({"AUTH": "private-auth-sentinel"}), on_rejected=lambda reason: None,
                ssl_context=server.ssl_context)
            try:
                with self.assertLogs(level="DEBUG") as captured:
                    iterator = source.stream(None)
                    await anext(iterator)
                    logging.getLogger("websockets.client").debug("outside-websocket")
                    logging.getLogger("relay.tests.app").debug("outside-app")
                    await iterator.aclose()
                    await source.aclose()
                output = "\n".join(captured.output)
                self.assertNotIn("private-", output)
                self.assertIn("outside-websocket", output)
                self.assertIn("outside-app", output)
                self.assertEqual(received, ['{"a":"private-sub-sentinel"}'])
            finally:
                await source.aclose()

    async def test_sends_no_subscription_when_subscription_is_null(self) -> None:
        """Given null subscription; When opening then closing; Then send no application message."""
        received: list[str | bytes] = []
        done = asyncio.Event()

        async def handler(connection: ServerConnection) -> None:
            await connection.send('{"payload":1}')
            async for message in connection:
                received.append(message)
            done.set()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server)
            try:
                iterator = source.stream(None)
                await anext(iterator)
                await iterator.aclose()
                await done.wait()
                self.assertEqual(received, [])
            finally:
                await source.aclose()
