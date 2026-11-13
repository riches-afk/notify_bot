import asyncio
import logging
import traceback
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polling import SourceError
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.manual.socks5_proxy import socks5_proxy
from tests.sources.http_fixture import HttpResponse
from tests.sources.proxy_fixture import (
    AUTH,
    DOMAIN,
    proxy_https_server,
    proxy_settings,
    proxy_tls_origin,
    stalled_proxy,
)


class HttpProxyTests(IsolatedAsyncioTestCase):
    async def test_fetches_verified_https_when_proxy_resolves_domain(self) -> None:
        """Given proxy-only DNS and optional auth; When fetching; Then verify TLS via SOCKS."""
        for auth in (None, AUTH):
            with proxy_https_server() as server, self.subTest(auth=auth is not None):
                async with asyncio.timeout(5), socks5_proxy(
                    credentials=auth, aliases=(DOMAIN,),
                ) as proxy:
                    source = HttpJsonPollSource(HttpExecutionSettings(
                        server.url.replace("127.0.0.1", DOMAIN) + "/private-path",
                        "payload", "json", proxy=proxy_settings(proxy, auth),
                        secret_headers=(("X-Private", "TOKEN"),),
                    ), RecordingSecrets({"TOKEN": "private-token"}))
                    server.enqueue(HttpResponse(body=b'[{"payload":42}]'))
                    try:
                        with patch("ssl.create_default_context", return_value=server.ssl_context):
                            batch = await source.fetch(None)
                        self.assertEqual(batch.events[0].content.model_dump(),
                                         {"kind": "json", "value": 42})
                        self.assertEqual([(r.host, r.port, r.atyp) for r in proxy.requests],
                                         [(DOMAIN, server.server_port, 3)])
                        self.assertEqual(proxy.connection_count, 1)
                        self.assertEqual(proxy.auth_failures, 0)
                        self.assertEqual(server.records.get_nowait().headers["x-private"],
                                         "private-token")
                    finally:
                        await source.aclose()
                self.assertTrue(proxy.closed)
                self.assertEqual(proxy.active_connections, 0)

    async def test_never_falls_back_when_proxy_rejects_or_authentication_fails(self) -> None:
        """Given a reachable origin; When SOCKS fails; Then never contact it or leak secrets."""
        for reject, auth in ((True, AUTH), (False, ("wrong-user", "wrong-password"))):
            with proxy_https_server() as server:
                async with asyncio.timeout(5), socks5_proxy(
                    credentials=AUTH, reject=reject,
                ) as proxy:
                    source = HttpJsonPollSource(HttpExecutionSettings(
                        server.url + "/private-path", "payload", "json",
                        proxy=proxy_settings(proxy, auth),
                    ), RecordingSecrets())
                    try:
                        with (patch("ssl.create_default_context", return_value=server.ssl_context),
                              self.assertLogs(level="DEBUG") as captured):
                            with self.assertRaises(SourceError) as failure:
                                await source.fetch(None)
                            logging.getLogger("relay.tests").debug("outside-http")
                        text = "".join(traceback.format_exception(failure.exception))
                        output = text + "\n".join(captured.output)
                        for secret in (*AUTH, *auth, "private-path", server.url, proxy.url):
                            self.assertNotIn(secret, output)
                        self.assertEqual(failure.exception.code, "request")
                        self.assertEqual(proxy.connection_count, 1)
                        self.assertTrue(server.records.empty())
                    finally:
                        await source.aclose()

    async def test_rejects_tls_when_proxy_tunnels_an_untrusted_certificate(self) -> None:
        """Given an untrusted origin CA; When SOCKS connects; Then TLS still rejects it."""
        async with (
            asyncio.timeout(5), proxy_tls_origin() as server,
            socks5_proxy(aliases=(DOMAIN,)) as proxy,
        ):
            source = HttpJsonPollSource(HttpExecutionSettings(
                server.url, "payload", "json", proxy=proxy_settings(proxy),
            ), RecordingSecrets())
            try:
                with self.assertRaises(SourceError) as failure:
                    await source.fetch(None)
                self.assertEqual(failure.exception.code, "request")
                self.assertEqual(len(proxy.requests), 1)
                self.assertEqual(proxy.requests[0].atyp, 3)
                self.assertFalse(server.entered.is_set())
            finally:
                await source.aclose()

    async def test_preserves_response_policy_when_https_uses_proxy(self) -> None:
        """Given redirects or excess decoded bytes; When fetching; Then keep one bounded GET."""
        with proxy_https_server() as server:
            async with asyncio.timeout(5), socks5_proxy(aliases=(DOMAIN,)) as proxy:
                settings = HttpExecutionSettings(
                    server.url.replace("127.0.0.1", DOMAIN), "payload", "json",
                    proxy=proxy_settings(proxy), max_decoded_response_bytes=2,
                )
                for response, code in (
                    (HttpResponse(status=307, headers=(("Location", server.url + "/target"),)),
                     "response"), (HttpResponse(body=b"[] "), "limit"),
                ):
                    source = HttpJsonPollSource(settings, RecordingSecrets())
                    server.enqueue(response)
                    try:
                        with (patch("ssl.create_default_context", return_value=server.ssl_context),
                              self.assertRaises(SourceError) as failure):
                            await source.fetch(None)
                        self.assertEqual(failure.exception.code, code)
                    finally:
                        await source.aclose()
                self.assertEqual(server.records.qsize(), 2)
                self.assertEqual(proxy.connection_count, 2)

    def test_rejects_injected_client_when_proxy_policy_is_configured(self) -> None:
        """Given an injected client; When configuring SOCKS; Then reject a possible bypass."""
        settings = HttpExecutionSettings("https://unused.invalid", "payload", "json")
        with self.assertRaises(SourceError):
            HttpJsonPollSource(replace(settings, proxy=Socks5Proxy("127.0.0.1", 1)),
                               RecordingSecrets(), client_factory=httpx.AsyncClient)

    async def test_drains_request_when_proxy_fetch_is_cancelled(self) -> None:
        """Given pending response headers; When cancelled; Then close the tunneled request."""
        async with (
            asyncio.timeout(5), proxy_tls_origin() as server,
            socks5_proxy(aliases=(DOMAIN,)) as proxy,
        ):
            server.release.clear()
            source = HttpJsonPollSource(HttpExecutionSettings(
                server.url, "payload", "json", proxy=proxy_settings(proxy),
            ), RecordingSecrets())
            try:
                with patch("ssl.create_default_context", return_value=server.ssl_context):
                    pending = asyncio.create_task(source.fetch(None))
                    try:
                        await server.entered.wait()
                        pending.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await pending
                    finally:
                        server.release.set()
                        await asyncio.gather(pending, return_exceptions=True)
            finally:
                await source.aclose()
        self.assertTrue(proxy.closed)
        self.assertEqual(proxy.active_connections, 0)

    async def test_closes_socket_when_cancelled_during_socks_handshake(self) -> None:
        """Given stalled SOCKS negotiation; When cancelled; Then the proxy observes client EOF."""
        async with asyncio.timeout(5), stalled_proxy() as proxy:
            source = HttpJsonPollSource(HttpExecutionSettings(
                "https://proxy-target.invalid", "payload", "json", proxy=proxy.settings,
            ), RecordingSecrets())
            pending = asyncio.create_task(source.fetch(None))
            try:
                await proxy.entered.wait()
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                await asyncio.wait_for(proxy.disconnected.wait(), 0.5)
            finally:
                await asyncio.gather(pending, return_exceptions=True)
                await source.aclose()

    async def test_times_out_when_socks_handshake_stalls(self) -> None:
        """Given stalled SOCKS; When the connect budget expires; Then fail and close the socket."""
        async with asyncio.timeout(1), stalled_proxy() as proxy:
            source = HttpJsonPollSource(HttpExecutionSettings(
                "https://proxy-target.invalid", "payload", "json", proxy=proxy.settings,
                timeout_seconds=0.03,
            ), RecordingSecrets())
            try:
                with self.assertRaises(SourceError) as failure:
                    await source.fetch(None)
                self.assertEqual(failure.exception.code, "request")
                await proxy.disconnected.wait()
            finally:
                await source.aclose()
