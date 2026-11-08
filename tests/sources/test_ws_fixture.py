import asyncio
import logging
import ssl
import threading
from contextlib import AsyncExitStack
from http import HTTPStatus
from unittest import IsolatedAsyncioTestCase

from websockets.asyncio.client import connect
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK, InvalidStatus
from websockets.http11 import Request, Response

from tests.sources.ws_fixture import WssServer, wss_server


def _connect(
    server: WssServer, path: str = "", headers: tuple[tuple[str, str], ...] = (),
) -> connect:
    logger = logging.Logger("relay.tests.wss-client")
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return connect(
        server.url + path, ssl=server.ssl_context, proxy=None, additional_headers=headers,
        open_timeout=2, close_timeout=2, logger=logger,
    )


class WssFixtureTests(IsolatedAsyncioTestCase):
    async def test_exchanges_subscription_when_client_trusts_certificate(self) -> None:
        """Given verified WSS; When subscribing; Then headers and both messages traverse TLS."""
        received: asyncio.Queue[tuple[str, str, str | bytes]] = asyncio.Queue(maxsize=1)

        async def handler(connection: ServerConnection) -> None:
            assert connection.request is not None
            received.put_nowait((connection.request.path,
                                connection.request.headers["Authorization"],
                                await connection.recv()))
            await server.release.wait()
            await connection.send('{"id":"event-1"}')

        async with asyncio.timeout(5), wss_server(handler) as server:
            async with _connect(
                server, "/stream", (("Authorization", "syntheticsecret"),),
            ) as client:
                await client.send('{"subscribe":"updates"}')
                self.assertEqual(await received.get(),
                                 ("/stream", "syntheticsecret", '{"subscribe":"updates"}'))
                server.release.set()
                self.assertEqual(await client.recv(), '{"id":"event-1"}')
            self.assertEqual(server.ssl_context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(server.ssl_context.check_hostname)

    async def test_rejects_certificate_when_client_uses_default_trust(self) -> None:
        """Given a self-signed certificate; When trust is absent; Then TLS fails before handling."""
        entered = asyncio.Event()

        async def handler(connection: ServerConnection) -> None:
            entered.set()

        async with asyncio.timeout(5), wss_server(handler) as server:
            with self.assertRaises(ssl.SSLCertVerificationError):
                async with connect(server.url, proxy=None, open_timeout=2):
                    self.fail("untrusted TLS connected")
            self.assertFalse(entered.is_set())

    async def test_rejects_hostname_when_trusted_certificate_has_different_san(self) -> None:
        """Given IP-only trust; When verifying localhost; Then hostname verification fails."""
        async with asyncio.timeout(5), wss_server(ServerConnection.wait_closed) as server:
            with self.assertRaises(ssl.SSLCertVerificationError):
                async with connect(server.url, ssl=server.ssl_context, server_hostname="localhost",
                                   proxy=None, open_timeout=2):
                    self.fail("mismatched hostname connected")

    async def test_rejects_handshake_when_request_hook_denies_access(self) -> None:
        """Given a denial hook; When opening WSS; Then return 401 without running the handler."""
        entered = asyncio.Event()

        async def handler(connection: ServerConnection) -> None:
            entered.set()

        def deny(connection: ServerConnection, request: Request) -> Response:
            return connection.respond(HTTPStatus.UNAUTHORIZED, "synthetic denial")

        async with asyncio.timeout(5), wss_server(handler, process_request=deny) as server:
            with self.assertRaises(InvalidStatus) as failure:
                async with _connect(server):
                    self.fail("denied handshake connected")
            self.assertEqual(failure.exception.response.status_code, 401)
            self.assertFalse(entered.is_set())

    async def test_delays_handshake_when_request_hook_waits_for_release(self) -> None:
        """Given a gated upgrade; When releasing it; Then deliver data only after the gate opens."""
        entered = asyncio.Event()

        async def gate(connection: ServerConnection, request: Request) -> None:
            entered.set()
            await server.release.wait()

        async def handler(connection: ServerConnection) -> None:
            await connection.send("ready")

        async def receive() -> str | bytes:
            async with _connect(server) as client:
                return await client.recv()

        async with (
            asyncio.timeout(5), wss_server(handler, process_request=gate) as server,
            asyncio.TaskGroup() as tasks,
        ):
            pending = tasks.create_task(receive())
            await entered.wait()
            self.assertFalse(pending.done())
            server.release.set()
            self.assertEqual(await pending, "ready")

    async def test_follows_owned_redirect_when_request_hook_changes_path(self) -> None:
        """Given a loopback redirect; When opening WSS; Then the redirected handler sends data."""
        paths: asyncio.Queue[str] = asyncio.Queue(maxsize=2)

        async def redirect(connection: ServerConnection, request: Request) -> Response | None:
            paths.put_nowait(request.path)
            if request.path == "/redirect":
                response = connection.respond(HTTPStatus.TEMPORARY_REDIRECT, "redirect")
                response.headers["Location"] = server.url + "/stream"
                return response
            return None

        async def handler(connection: ServerConnection) -> None:
            await connection.send("redirected")

        async with asyncio.timeout(5), wss_server(handler, process_request=redirect) as server:
            async with _connect(server, "/redirect") as client:
                self.assertEqual(await client.recv(), "redirected")
            self.assertEqual((paths.get_nowait(), paths.get_nowait()), ("/redirect", "/stream"))

    async def test_rejects_subscription_when_handler_closes_with_policy_error(self) -> None:
        """Given subscription rejection; When sending invalid data; Then receive close 1008."""
        async def handler(connection: ServerConnection) -> None:
            if await connection.recv() == "invalid subscription":
                await connection.close(1008, "subscription rejected")

        async with asyncio.timeout(5), wss_server(handler) as server, _connect(server) as client:
            await client.send("invalid subscription")
            with self.assertRaises(ConnectionClosedError):
                await client.recv()
            self.assertEqual(client.close_code, 1008)
            self.assertEqual(client.close_reason, "subscription rejected")

    async def test_replays_message_when_client_reconnects_after_server_close(self) -> None:
        """Given a replay script; When reconnecting; Then distinct connections repeat the data."""
        connections: asyncio.Queue[ServerConnection] = asyncio.Queue(maxsize=2)

        async def handler(connection: ServerConnection) -> None:
            connections.put_nowait(connection)
            await connection.send('{"id":"replay"}')
            await connection.close(1001, "reconnect")

        async with asyncio.timeout(5), wss_server(handler) as server:
            for _ in range(2):
                async with _connect(server) as client:
                    self.assertEqual(await client.recv(), '{"id":"replay"}')
                    with self.assertRaises(ConnectionClosedOK):
                        await client.recv()
                    self.assertEqual(client.close_code, 1001)
            self.assertIsNot(connections.get_nowait(), connections.get_nowait())

    async def test_delivers_bad_frames_when_handler_sends_malformed_text_and_binary(self) -> None:
        """Given invalid JSON and binary; When receiving; Then preserve their exact wire types."""
        async def handler(connection: ServerConnection) -> None:
            await connection.send("{malformed syntheticsecret")
            await connection.send(b"\x00\xffsyntheticsecret")

        async with asyncio.timeout(5), wss_server(handler) as server:
            with self.assertLogs(level="DEBUG") as captured:
                async with _connect(server) as client:
                    self.assertEqual(await client.recv(), "{malformed syntheticsecret")
                    self.assertEqual(await client.recv(), b"\x00\xffsyntheticsecret")
                logging.getLogger("relay.tests.outside").debug("outside-marker")
            self.assertNotIn("syntheticsecret", "\n".join(captured.output))
            self.assertFalse(any(record.name == "relay.tests.wss-server"
                                 for record in captured.records))
            self.assertIn("outside-marker", [record.getMessage() for record in captured.records])

    async def test_closes_with_size_error_when_handler_exceeds_client_limit(self) -> None:
        """Given a large server frame; When a size-limited client receives; Then close with 1009."""
        async def handler(connection: ServerConnection) -> None:
            await connection.send("x" * 128)
            await connection.wait_closed()

        async with (
            asyncio.timeout(5), wss_server(handler) as server,
            connect(server.url, ssl=server.ssl_context, proxy=None, max_size=16,
                    open_timeout=2, close_timeout=2) as client,
        ):
            with self.assertRaises(ConnectionClosedError) as failure:
                await client.recv()
            assert failure.exception.sent is not None
            self.assertEqual(failure.exception.sent.code, 1009)

    async def test_uses_connection_subclass_when_public_factory_hook_is_provided(self) -> None:
        """Given a public connection subclass; When accepting WSS; Then run its real handler."""
        class MarkedConnection(ServerConnection):
            marker = "custom connection"

        async def handler(connection: ServerConnection) -> None:
            assert isinstance(connection, MarkedConnection)
            await connection.send(connection.marker)

        async with (
            asyncio.timeout(5), wss_server(handler, create_connection=MarkedConnection) as server,
            _connect(server) as client,
        ):
            self.assertEqual(await client.recv(), "custom connection")

    async def test_drains_resources_when_fixture_closes_with_idle_client(self) -> None:
        """Given idle WSS; When the fixture exits; Then drain sockets, handlers and certificates."""
        before_tasks, before_threads = asyncio.all_tasks(), threading.enumerate()
        entered, finished = asyncio.Event(), asyncio.Event()

        async def handler(connection: ServerConnection) -> None:
            entered.set()
            try:
                await connection.wait_closed()
            finally:
                finished.set()

        async with asyncio.timeout(5), AsyncExitStack() as clients:
            async with wss_server(handler) as server:
                sockets = server.server.sockets
                client = await clients.enter_async_context(_connect(server))
                await entered.wait()
                self.assertTrue(server.certificate_path.is_file())
                self.assertTrue((server.certificate_path.parent / "key.pem").is_file())
            await client.wait_closed()
            self.assertEqual(client.close_code, 1001)
        self.assertTrue(finished.is_set())
        self.assertTrue(all(sock.fileno() == -1 for sock in sockets))
        self.assertFalse(server.certificate_path.parent.exists())
        self.assertEqual(asyncio.all_tasks(), before_tasks)
        self.assertEqual(threading.enumerate(), before_threads)

    async def test_releases_gate_when_context_body_raises(self) -> None:
        """Given a gated handler; When the caller raises; Then release and drain without masking."""
        entered, finished = asyncio.Event(), asyncio.Event()

        async def handler(connection: ServerConnection) -> None:
            entered.set()
            await server.release.wait()
            await connection.wait_closed()
            finished.set()

        async with asyncio.timeout(5), AsyncExitStack() as clients:
            with self.assertRaisesRegex(LookupError, "synthetic caller failure"):
                async with wss_server(handler) as server:
                    await clients.enter_async_context(_connect(server))
                    await entered.wait()
                    raise LookupError("synthetic caller failure")
        self.assertTrue(finished.is_set())
        self.assertFalse(server.certificate_path.parent.exists())
