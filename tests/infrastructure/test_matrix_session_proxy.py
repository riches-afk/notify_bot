import asyncio
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp import web

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure import matrix_api as nio
from relay_engine.infrastructure.matrix_operator_resources import (
    MatrixOperatorSettings,
    operator_client,
)
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from tests.application.blocking_fixture import turn
from tests.infrastructure.matrix_proxy_fixture import (
    PROXY_AUTH,
    PROXY_TARGET,
    proxy_connection,
    proxy_matrix_server,
    resolved_proxy,
)
from tests.infrastructure.matrix_session_fixture import message, pin_receiver
from tests.infrastructure.matrix_transport_fixture import held_http_close
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_state import MatrixFault, MatrixIdentity
from tests.manual.socks5_proxy import socks5_proxy


class MatrixSessionProxyTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "sender"
        self.server = await self.enterAsyncContext(proxy_matrix_server())
        self.proxy = await self.enterAsyncContext(socks5_proxy(
            credentials=PROXY_AUTH, aliases=(PROXY_TARGET,),
        ))
        self.connection = proxy_connection(self.server)
        with create_matrix_state(self.connection, self.path):
            pass
        self.options = MatrixOptions(crypto_store_path=str(self.path), timeout_seconds=3)
        receiver_id = self.server.provision("receiver", "RECEIVER")
        self.receiver = await self.enterAsyncContext(matrix_peer(
            self.server, receiver_id, self.root / "receiver",
        ))
        pin_receiver(self.connection, self.path, self.receiver)
        self.session = NioMatrixSession(
            self.options, self.connection, ssl_context=self.server.client_ssl_context,
            proxy=resolved_proxy(self.proxy, PROXY_AUTH),
        )
        self.addAsyncCleanup(self.session.aclose)
        self.server.records.clear()

    async def test_decrypts_when_native_sender_uses_authenticated_remote_dns_proxy(self) -> None:
        """Given pinned native peers; When sending over SOCKS; Then decrypt exact plaintext."""
        with self.assertLogs(level="DEBUG") as captured:
            receipt = await self.session.send_encrypted(message(self.server))
            logging.getLogger("relay_engine.test").debug("application-visible")
        response = await self.receiver.full_sync()
        event = response.rooms.join[self.server.room_id].timeline.events[0]
        self.assertIsInstance(event, RoomMessageText)
        assert isinstance(event, RoomMessageText)
        self.assertTrue(event.decrypted)
        self.assertEqual(event.body, message(self.server).body)
        self.assertEqual(self.receiver.room_key_count, 1)
        self.assertEqual(receipt.event_id, self.server.timeline[0].event.event_id)
        self.assertNotIn("plaintext_room", [record.kind for record in self.server.records])
        self.assertEqual(self.proxy.connection_count, 1)
        self.assertEqual([(request.host, request.atyp) for request in self.proxy.requests],
                         [(PROXY_TARGET, 3)])
        output = "\n".join(captured.output)
        self.assertIn("application-visible", output)
        for private in (*PROXY_AUTH, self.connection.homeserver, self.connection.access_token,
                        self.connection.pickle_key, message(self.server).body):
            self.assertNotIn(private, output)

    async def test_preserves_unknown_or_rate_limit_when_tunneled_room_attempt_fails(self) -> None:
        """Given room entry; When disconnected or throttled; Then one attempt keeps its category."""
        for fault, category in ((MatrixFault(disconnect=True), "unknown"),
                                (MatrixFault(status=429), "rate_limited")):
            self.server.records.clear()
            self.server.faults["room_send"] = fault
            with self.assertRaises(MatrixSessionError) as raised:
                await self.session.send_encrypted(message(self.server))
            self.assertEqual(raised.exception.category, category)
            self.assertEqual([record.kind for record in self.server.records].count("room_send"), 1)

    async def test_rejects_when_receiver_pin_is_absent_despite_proxy_success(self) -> None:
        """Given an unpinned peer; When sending over SOCKS; Then no keys or room data leave."""
        identity = self.server.provision("untrusted", "UNTRUSTED")
        async with matrix_peer(self.server, identity, self.root / "untrusted"):
            self.server.records.clear()
            with self.assertRaises(MatrixSessionError):
                await self.session.send_encrypted(message(self.server))
            self.assertTrue(self.proxy.requests)
            self.assertFalse(any(record.kind in {"room_send", "to_device", "plaintext_room"}
                                 for record in self.server.records))

    async def test_keeps_unknown_when_proxy_rejects_reconnect_at_room_send(self) -> None:
        # Given: successful native sharing followed by a forced tunnel reconnect.
        original = self.server.events.to_device

        async def share(request: web.Request, identity: MatrixIdentity) -> web.Response:
            response = await original(request, identity)
            response.force_close()
            self.proxy._reject = True
            return response

        # When: the proxy refuses the next CONNECT after room-send entry.
        with patch.object(self.server.events, "to_device", share), self.assertRaises(
            MatrixSessionError,
        ) as raised:
            await self.session.send_encrypted(message(self.server))

        # Then: preserve uncertainty without direct fallback or an internal retry.
        self.assertEqual(raised.exception.category, "unknown")
        self.assertEqual(self.proxy.connection_count, 2)
        self.assertEqual(len(self.proxy.requests), 2)
        self.assertNotIn("room_send", [record.kind for record in self.server.records])
        self.assertEqual(self.server.timeline_count, 0)

    async def test_holds_store_when_cancelled_proxy_send_is_physically_draining(self) -> None:
        """Given held proxy query; When cancelled twice; Then retain store until HTTP closes."""
        fault = MatrixFault(hold=True)
        self.server.faults["query"] = fault
        async with held_http_close() as gate:
            sending = asyncio.create_task(self.session.send_encrypted(message(self.server)))
            try:
                async with asyncio.timeout(3):
                    await fault.entered.wait()
                sending.cancel("first")
                await gate.entered.wait()
                sending.cancel("second")
                await turn()
                self.assertFalse(sending.done())
                with self.assertRaises(MatrixSessionError):
                    open_matrix_state(self.connection, self.path)
                gate.release.set()
                with self.assertRaises(asyncio.CancelledError) as raised:
                    await sending
                self.assertEqual(raised.exception.args, ("first",))
                with open_matrix_state(self.connection, self.path) as state:
                    self.assertEqual(state.identity.device_id, self.connection.device_id)
            finally:
                gate.release.set()
                fault.release.set()
                await asyncio.gather(sending, return_exceptions=True)
                await fault.finished.wait()


class MatrixOperatorProxyTests(IsolatedAsyncioTestCase):
    async def test_routes_operator_when_bootstrap_or_attached_store_uses_same_proxy(self) -> None:
        """Given a resolved proxy; When operator whoami runs; Then tunnel and close resources."""
        for attached in (False, True):
            with self.subTest(attached=attached), TemporaryDirectory() as directory:
                async with proxy_matrix_server() as server, socks5_proxy(
                    credentials=PROXY_AUTH, aliases=(PROXY_TARGET,),
                ) as proxy:
                    path = Path(directory) / "operator"
                    connection = proxy_connection(server)
                    endpoint = resolved_proxy(proxy, PROXY_AUTH)
                    settings = MatrixOperatorSettings(
                        MatrixOptions(crypto_store_path=str(path)), connection, endpoint,
                    )
                    state = create_matrix_state(connection, path) if attached else None
                    with patch(
                        "relay_engine.infrastructure.matrix_transport.ssl.create_default_context",
                        return_value=server.client_ssl_context,
                    ):
                        async with operator_client(settings, server.room_id, state) as client:
                            self.assertIs(client.settings.proxy, endpoint)
                            response = await client.whoami()
                            self.assertIsInstance(response, nio.WhoamiResponse)
                            session = client.client_session
                            assert session is not None
                    self.assertTrue(session.closed)
                    self.assertEqual([(request.host, request.atyp) for request in proxy.requests],
                                     [(PROXY_TARGET, 3)])
                    self.assertEqual(server.request_count, 1)
                    self.assertNotIn(PROXY_AUTH[1], repr(settings))
                    if attached:
                        with open_matrix_state(connection, path) as reopened:
                            self.assertEqual(reopened.identity.device_id, connection.device_id)
