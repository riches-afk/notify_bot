import asyncio
import logging
import traceback
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from websockets.asyncio.server import ServerConnection
from websockets.http11 import Request, Response
from websockets.proxy import parse_proxy

from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polling import SourceError
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.ws_connection import _socks5h_url
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.manual.socks5_proxy import socks5_proxy
from tests.sources.proxy_fixture import (
    AUTH,
    DOMAIN,
    proxy_settings,
    proxy_wss_server,
    stalled_proxy,
)
from tests.sources.test_ws_source_redirects import redirect
from tests.sources.ws_source_fixture import turn


class WsProxyTests(IsolatedAsyncioTestCase):
    async def test_receives_verified_wss_when_proxy_resolves_domain(self) -> None:
        """Given proxy-only DNS and optional auth; When streaming; Then verify WSS via SOCKS."""
        async def handler(connection: ServerConnection) -> None:
            await connection.send('{"payload":42}')
            await connection.wait_closed()

        for auth in (None, AUTH):
            async with asyncio.timeout(5), proxy_wss_server(handler) as server, socks5_proxy(
                credentials=auth, aliases=(DOMAIN,),
            ) as proxy:
                source = WsJsonSource(WebSocketExecutionSettings(
                    server.url, "payload", "json", proxy=proxy_settings(proxy, auth),
                ), RecordingSecrets(), on_rejected=lambda reason: None,
                    ssl_context=server.ssl_context)
                try:
                    with patch("urllib.request.proxy_bypass", side_effect=AssertionError):
                        batch = await anext(source.stream(None))
                    self.assertEqual(batch.events[0].content.model_dump(),
                                     {"kind": "json", "value": 42})
                    self.assertEqual([(r.host, r.atyp) for r in proxy.requests], [(DOMAIN, 3)])
                    self.assertEqual(proxy.connection_count, 1)
                    self.assertEqual(proxy.auth_failures, 0)
                finally:
                    await source.aclose()
            self.assertTrue(proxy.closed)
            self.assertEqual(proxy.active_connections, 0)

    async def test_never_falls_back_when_proxy_rejects_or_authentication_fails(self) -> None:
        """Given a reachable direct origin; When proxy fails; Then do not connect or leak data."""
        requests: list[str] = []

        def hook(connection: ServerConnection, request: Request) -> None:
            requests.append(request.path)

        for reject, auth in ((True, AUTH), (False, ("wrong-user", "wrong-password"))):
            async with (
                asyncio.timeout(5),
                proxy_wss_server(ServerConnection.wait_closed, process_request=hook) as server,
                socks5_proxy(credentials=AUTH, reject=reject) as proxy,
            ):
                url = server.url.replace(DOMAIN, "127.0.0.1") + "/private-path"
                source = WsJsonSource(WebSocketExecutionSettings(
                    url, "payload", "json", proxy=proxy_settings(proxy, auth),
                    secret_headers=(("X-Private", "TOKEN"),),
                ), RecordingSecrets({"TOKEN": "private-token"}), on_rejected=lambda reason: None,
                    ssl_context=server.ssl_context)
                try:
                    with self.assertLogs(level="DEBUG") as captured:
                        with self.assertRaises(SourceError) as failure:
                            await anext(source.stream(None))
                        logging.getLogger("relay.tests").debug("outside-ws")
                    output = "".join(traceback.format_exception(failure.exception))
                    output += "\n".join(captured.output)
                    for secret in (*AUTH, *auth, "private-token", url, proxy.url):
                        self.assertNotIn(secret, output)
                    self.assertEqual(failure.exception.code, "request")
                    self.assertEqual(proxy.connection_count, 1)
                    self.assertEqual(requests, [])
                finally:
                    await source.aclose()

    async def test_rejects_untrusted_tls_when_socks_connects(self) -> None:
        """Given an untrusted certificate; When SOCKS establishes TCP; Then reject WSS TLS."""
        async with (
            asyncio.timeout(5), proxy_wss_server(ServerConnection.wait_closed) as server,
            socks5_proxy(aliases=(DOMAIN,)) as proxy,
        ):
            source = WsJsonSource(WebSocketExecutionSettings(
                server.url, "payload", "json", proxy=proxy_settings(proxy),
            ), RecordingSecrets(), on_rejected=lambda reason: None)
            try:
                with self.assertRaises(SourceError) as failure:
                    await anext(source.stream(None))
                self.assertEqual(failure.exception.code, "request")
                self.assertEqual([(r.host, r.atyp) for r in proxy.requests], [(DOMAIN, 3)])
            finally:
                await source.aclose()

    async def test_subscribes_once_when_proxy_follows_same_origin_redirect(self) -> None:
        """Given a relative redirect; When connecting via SOCKS; Then retain secrets and bounds."""
        requests: list[tuple[str, str]] = []
        subscriptions: list[str | bytes] = []

        def hook(connection: ServerConnection, request: Request) -> Response | None:
            requests.append((request.path, request.headers["X-Private"]))
            return redirect(connection, "/final") if request.path == "/" else None

        async def handler(connection: ServerConnection) -> None:
            subscriptions.append(await connection.recv())
            await connection.send('{"payload":1}')
            await connection.close()

        async with (
            asyncio.timeout(5), proxy_wss_server(handler, process_request=hook) as server,
            socks5_proxy(credentials=AUTH, aliases=(DOMAIN,)) as proxy,
        ):
            source = WsJsonSource(WebSocketExecutionSettings(
                server.url, "payload", "json", proxy=proxy_settings(proxy, AUTH),
                secret_headers=(("X-Private", "TOKEN"),), subscription_json={"subscribe": True},
            ), RecordingSecrets({"TOKEN": "private-token"}), on_rejected=lambda reason: None,
                ssl_context=server.ssl_context)
            try:
                self.assertEqual(len([batch async for batch in source.stream(None)]), 1)
                self.assertEqual(requests, [("/", "private-token"), ("/final", "private-token")])
                self.assertEqual(subscriptions, ['{"subscribe":true}'])
                self.assertEqual([(r.host, r.atyp) for r in proxy.requests], [(DOMAIN, 3)] * 2)
            finally:
                await source.aclose()

    async def test_blocks_redirect_before_second_connect_when_origin_is_unsafe(self) -> None:
        """Given hostile redirect locations; When proxied; Then never CONNECT to a new target."""
        location = ""
        chained = False
        requests: list[str] = []
        expected_requests: list[str] = []

        def hook(connection: ServerConnection, request: Request) -> Response:
            requests.append(request.path)
            if chained and request.path == "/":
                return redirect(connection, "/hop")
            return redirect(connection, location)

        async with (
            asyncio.timeout(10),
            proxy_wss_server(ServerConnection.wait_closed, process_request=hook) as server,
            socks5_proxy(credentials=AUTH, aliases=(DOMAIN, "other.invalid")) as proxy,
        ):
            destinations = (
                server.url.replace(DOMAIN, "other.invalid"),
                server.url.rsplit(":", 1)[0] + ":1", server.url.replace("wss:", "ws:"),
                server.url.replace("wss://", "wss://private-user:private-pass@"),
                "wss://[malformed", "wss://proxy-target.invalid:invalid", "//other.invalid/hop",
            )
            for destination, chain in (
                (destination, chain) for destination in destinations for chain in (False, True)
            ):
                location = destination
                chained = chain
                source = WsJsonSource(WebSocketExecutionSettings(
                    server.url, "payload", "json", proxy=proxy_settings(proxy, AUTH),
                    secret_headers=(("X-Private", "TOKEN"),),
                ), RecordingSecrets({"TOKEN": "private-token"}), on_rejected=lambda reason: None,
                    ssl_context=server.ssl_context)
                count = proxy.connection_count
                expected_requests.extend(("/", "/hop") if chained else ("/",))
                expected_count = count + (2 if chained else 1)
                try:
                    with self.assertRaises(SourceError) as failure:
                        await anext(source.stream(None))
                    self.assertEqual(failure.exception.code, "response")
                    self.assertTrue(failure.exception.__context__ is None
                                    or failure.exception.__suppress_context__)
                    self.assertEqual(proxy.connection_count, expected_count)
                    self.assertEqual([(r.host, r.atyp) for r in proxy.requests],
                                     [(DOMAIN, 3)] * expected_count)
                    self.assertNotIn("private-pass", "".join(
                        traceback.format_exception(failure.exception)))
                finally:
                    await source.aclose()
            self.assertEqual(requests, expected_requests)

    async def test_drains_handshake_when_cancelled_repeatedly_through_proxy(self) -> None:
        """Given a stalled proxied handshake; When repeatedly cancelled; Then drain owned work."""
        entered, release = asyncio.Event(), asyncio.Event()

        async def hook(connection: ServerConnection, request: Request) -> None:
            entered.set()
            await release.wait()

        before = asyncio.all_tasks()
        async with (
            asyncio.timeout(5),
            proxy_wss_server(ServerConnection.wait_closed, process_request=hook) as server,
            socks5_proxy(aliases=(DOMAIN,)) as proxy,
        ):
            source = WsJsonSource(WebSocketExecutionSettings(
                server.url, "payload", "json", proxy=proxy_settings(proxy),
            ), RecordingSecrets(), on_rejected=lambda reason: None, ssl_context=server.ssl_context)
            pending = asyncio.create_task(anext(source.stream(None)))
            try:
                await entered.wait()
                for _ in range(3):
                    pending.cancel()
                    await turn()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
            finally:
                release.set()
                await asyncio.gather(pending, return_exceptions=True)
                await source.aclose()
        self.assertTrue(proxy.closed)
        self.assertEqual(proxy.active_connections, 0)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_closes_socket_when_cancelled_during_socks_handshake(self) -> None:
        """Given stalled SOCKS negotiation; When cancelled; Then the proxy observes client EOF."""
        async with asyncio.timeout(5), stalled_proxy() as proxy:
            source = WsJsonSource(WebSocketExecutionSettings(
                "wss://proxy-target.invalid", "payload", "json", proxy=proxy.settings,
            ), RecordingSecrets(), on_rejected=lambda reason: None)
            pending = asyncio.create_task(anext(source.stream(None)))
            try:
                await proxy.entered.wait()
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                await asyncio.wait_for(proxy.disconnected.wait(), 0.5)
            finally:
                await asyncio.gather(pending, return_exceptions=True)
                await source.aclose()

    def test_encodes_credentials_when_proxy_endpoint_is_ipv6(self) -> None:
        """Given reserved credentials and IPv6; When building the URL; Then preserve components."""
        configured = parse_proxy(_socks5h_url(Socks5Proxy("::1", 1080, AUTH)))
        self.assertEqual((configured.scheme, configured.host, configured.port),
                         ("socks5h", "::1", 1080))
        self.assertEqual(configured.user_info, AUTH)

    async def test_times_out_when_socks_handshake_stalls(self) -> None:
        """Given stalled SOCKS; When the open budget expires; Then fail and close the socket."""
        async with asyncio.timeout(1), stalled_proxy() as proxy:
            source = WsJsonSource(WebSocketExecutionSettings(
                "wss://proxy-target.invalid", "payload", "json", proxy=proxy.settings,
                connect_timeout_seconds=0.03,
            ), RecordingSecrets(), on_rejected=lambda reason: None)
            try:
                with self.assertRaises(SourceError) as failure:
                    await anext(source.stream(None))
                self.assertEqual(failure.exception.code, "request")
                await proxy.disconnected.wait()
            finally:
                await source.aclose()
