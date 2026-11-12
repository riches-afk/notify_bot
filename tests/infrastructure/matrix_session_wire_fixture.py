from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp import web
from pydantic import JsonValue

from relay_engine.domain.matrix import MatrixMessage
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.infrastructure.matrix_session_fixture import message, pin_receiver, sender_state
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_server import MatrixServer, matrix_server
from tests.manual.matrix_state import MatrixIdentity


class MatrixSessionFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "sender"
        self.server = await self.enterAsyncContext(matrix_server())
        self.options, self.connection = sender_state(self.server, self.path)
        self.receiver_id = self.server.provision("receiver", "RECEIVER")
        self.receiver = await self.enterAsyncContext(matrix_peer(
            self.server, self.receiver_id, self.root / "receiver",
        ))
        pin_receiver(self.connection, self.path, self.receiver)
        self.session = self.new_session()
        self.addAsyncCleanup(self.session.aclose)
        self.server.records.clear()
        self.baseline = self.server.request_count

    def new_session(self) -> NioMatrixSession:
        return NioMatrixSession(self.options, self.connection,
                                ssl_context=self.server.client_ssl_context)

    async def send(self, transaction: str = "stable-delivery") -> None:
        await self.session.send_encrypted(message(self.server, transaction))

    async def assert_blocked(self, outgoing: MatrixMessage | None = None) -> None:
        with self.assertRaises(MatrixSessionError):
            await self.session.send_encrypted(outgoing or message(self.server))
        self.assertEqual(self.server.timeline_count, 0)
        self.assertFalse(any(record.kind == "room_send" for record in self.server.records))

    def receiver_device(self) -> OlmDevice:
        return OlmDevice(self.receiver_id.user_id, self.receiver_id.device_id,
                         self.receiver.identity_keys)


@contextmanager
def query_reply(server: MatrixServer, reply: dict[str, JsonValue]) -> Iterator[None]:
    original = server.keys.query

    async def query(request: web.Request) -> web.Response:
        if len([record for record in server.records if record.kind == "query"]) == 1:
            return await original(request)
        return web.json_response(reply)

    with patch.object(server.keys, "query", query):
        yield


@contextmanager
def own_query_reply(server: MatrixServer, reply: dict[str, JsonValue]) -> Iterator[None]:
    async def query(request: web.Request) -> web.Response:
        return web.json_response(reply)

    with patch.object(server.keys, "query", query):
        yield


@contextmanager
def accepted_ack_loss(server: MatrixServer) -> Iterator[None]:
    original = server.events.room_send

    async def send(request: web.Request, identity: MatrixIdentity) -> web.Response:
        await original(request, identity)
        transport = request.transport
        assert transport is not None
        transport.abort()
        return web.Response(status=500)

    with patch.object(server.events, "room_send", send):
        yield
