import asyncio
from unittest import IsolatedAsyncioTestCase

from websockets.asyncio.server import ServerConnection

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polling import SourceError
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from tests.sources.ws_fixture import wss_server
from tests.sources.ws_source_fixture import source_for, turn


class WsSourceLifecycleTests(IsolatedAsyncioTestCase):
    async def test_rejects_overlap_when_iterator_is_reserved(self) -> None:
        """Given a reserved iterator; When creating another; Then reject until explicit close."""
        async with asyncio.timeout(5), wss_server(ServerConnection.wait_closed) as server:
            source = source_for(server)
            iterator = source.stream(None)
            try:
                with self.assertRaises(ValueConstraintError):
                    source.stream(None)
                await iterator.aclose()
                await source.stream(None).aclose()
            finally:
                await source.aclose()

    async def test_closes_paused_iterator_when_source_is_closed(self) -> None:
        """Given a yielded message; When closing the source; Then peer closes before return."""
        connections: list[ServerConnection] = []

        async def handler(connection: ServerConnection) -> None:
            connections.append(connection)
            await connection.send('{"payload":1}')
            await connection.wait_closed()

        before = asyncio.all_tasks()
        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server)
            iterator = source.stream(None)
            await anext(iterator)
            await source.aclose()
            await source.aclose()
            self.assertIsNotNone(connections[0].close_code)
            self.assertEqual(asyncio.all_tasks(), before)
            with self.assertRaises(StopAsyncIteration):
                await anext(iterator)
            with self.assertRaises(SourceError):
                source.stream(None)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_drains_idle_receive_when_repeatedly_cancelled(self) -> None:
        """Given idle receive; When repeatedly cancelled; Then no owned tasks survive."""
        entered = asyncio.Event()

        async def handler(connection: ServerConnection) -> None:
            entered.set()
            await connection.wait_closed()

        before = asyncio.all_tasks()
        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server)
            iterator = source.stream(None)
            pending = asyncio.create_task(anext(iterator))
            try:
                await entered.wait()
                with self.assertRaises(ValueConstraintError):
                    await anext(iterator)
                for _ in range(3):
                    pending.cancel()
                    await turn()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                self.assertEqual(asyncio.all_tasks(), before)
                await source.stream(None).aclose()
            finally:
                await asyncio.gather(pending, return_exceptions=True)
                await source.aclose()
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_settles_receive_when_source_closes_active_iterator(self) -> None:
        """Given a pending advance; When source closes; Then cancel and settle before returning."""
        entered = asyncio.Event()

        async def handler(connection: ServerConnection) -> None:
            entered.set()
            await connection.wait_closed()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server)
            pending = asyncio.create_task(anext(source.stream(None)))
            await entered.wait()
            await source.aclose()
            with self.assertRaises(asyncio.CancelledError):
                await pending

    async def test_fails_heartbeat_when_peer_stops_reading_transport(self) -> None:
        """Given paused reads; When no pong arrives; Then heartbeat ends the attempt."""
        connections: list[ServerConnection] = []

        async def handler(connection: ServerConnection) -> None:
            connections.append(connection)
            connection.transport.pause_reading()
            await connection.wait_closed()

        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", heartbeat_seconds=0.03,
                close_timeout_seconds=0.03,
            ))
            try:
                with self.assertRaises(SourceError) as failure:
                    await anext(source.stream(None))
                self.assertEqual(failure.exception.code, "request")
            finally:
                for connection in connections:
                    connection.transport.resume_reading()
                await source.aclose()

    async def test_drains_close_when_cancelled_repeatedly(self) -> None:
        """Given blocked reads; When repeatedly cancelling close; Then wait for physical close."""
        connections: list[ServerConnection] = []

        async def handler(connection: ServerConnection) -> None:
            connections.append(connection)
            await connection.send('{"payload":1}')
            connection.transport.pause_reading()
            await connection.wait_closed()

        before = asyncio.all_tasks()
        async with asyncio.timeout(5), wss_server(handler) as server:
            source = source_for(server, WebSocketExecutionSettings(
                server.url, "payload", "json", close_timeout_seconds=0.1,
            ))
            await anext(source.stream(None))
            closing = asyncio.create_task(source.aclose())
            try:
                for _ in range(3):
                    await turn()
                    closing.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await closing
            finally:
                for connection in connections:
                    connection.transport.resume_reading()
                await asyncio.gather(closing, return_exceptions=True)
                await source.aclose()
        self.assertEqual(asyncio.all_tasks(), before)
