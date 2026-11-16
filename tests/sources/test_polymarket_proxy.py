import asyncio
import logging
import traceback
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.manual.socks5_proxy import socks5_proxy
from tests.sources.http_fixture import HttpResponse
from tests.sources.polymarket_fixture import event, response
from tests.sources.proxy_fixture import (
    AUTH,
    DOMAIN,
    proxy_https_server,
    proxy_settings,
    proxy_tls_origin,
    stalled_proxy,
)


class PolymarketProxyTests(IsolatedAsyncioTestCase):
    async def test_observes_verified_page_when_proxy_resolves_domain(self) -> None:
        """Given proxy-only DNS and optional auth; When polling; Then observe the TLS page."""
        for auth in (None, AUTH):
            with proxy_https_server() as server, self.subTest(auth=auth is not None):
                async with asyncio.timeout(5), socks5_proxy(
                    credentials=auth, aliases=(DOMAIN,),
                ) as proxy:
                    source = PolymarketTop10Source(
                        PolymarketSettings(proxy=proxy_settings(proxy, auth)),
                        endpoint=server.url.replace("127.0.0.1", DOMAIN) + "/events",
                    )
                    server.enqueue(response([event("parent-proxy", "parent-proxy")]))
                    try:
                        with patch("ssl.create_default_context", return_value=server.ssl_context):
                            batch = await source.fetch(None)
                        self.assertTrue(batch.has_checkpoint)
                        self.assertEqual(len(batch.events), 1)
                        self.assertIn("parent-proxy", batch.events[0].content.model_dump()["text"])
                        self.assertEqual([(r.host, r.port, r.atyp) for r in proxy.requests],
                                         [(DOMAIN, server.server_port, 3)])
                        request = server.records.get_nowait()
                        self.assertEqual(request.path, "/events")
                        self.assertEqual(request.query, "active=true&closed=false&archived=false&"
                                         "order=volume24hr&ascending=false&limit=10&offset=0")
                        self.assertEqual(proxy.auth_failures, 0)
                    finally:
                        await source.aclose()
                self.assertTrue(proxy.closed)
                self.assertEqual(proxy.active_connections, 0)

    async def test_never_contacts_direct_origin_when_proxy_fails(self) -> None:
        """Given a reachable origin; When SOCKS fails; Then fail without fallback."""
        for reject, auth in ((True, AUTH), (False, ("wrong-user", "wrong-password"))):
            with proxy_https_server() as server:
                async with asyncio.timeout(5), socks5_proxy(
                    credentials=AUTH, reject=reject,
                ) as proxy:
                    source = PolymarketTop10Source(
                        PolymarketSettings(proxy=proxy_settings(proxy, auth)),
                        endpoint=server.url + "/private-events",
                    )
                    try:
                        with (patch("ssl.create_default_context", return_value=server.ssl_context),
                              self.assertLogs(level="DEBUG") as captured):
                            with self.assertRaises(SourceError) as failure:
                                await source.fetch(None)
                            logging.getLogger("relay.tests").debug("outside-polymarket")
                        output = "".join(traceback.format_exception(failure.exception))
                        output += "\n".join(captured.output)
                        for secret in (*AUTH, *auth, "private-events", server.url, proxy.url):
                            self.assertNotIn(secret, output)
                        self.assertEqual(failure.exception.code, "request")
                        self.assertEqual(proxy.connection_count, 1)
                        self.assertTrue(server.records.empty())
                    finally:
                        await source.aclose()

    async def test_rejects_untrusted_tls_when_proxy_connects(self) -> None:
        """Given an unknown certificate; When proxying HTTPS; Then reject before the GET."""
        async with (
            asyncio.timeout(5), proxy_tls_origin() as server,
            socks5_proxy(aliases=(DOMAIN,)) as proxy,
        ):
            source = PolymarketTop10Source(
                PolymarketSettings(proxy=proxy_settings(proxy)), endpoint=server.url + "/events",
            )
            try:
                with self.assertRaises(SourceError) as failure:
                    await source.fetch(None)
                self.assertEqual(failure.exception.code, "request")
                self.assertEqual(len(proxy.requests), 1)
                self.assertEqual(proxy.requests[0].atyp, 3)
                self.assertFalse(server.entered.is_set())
            finally:
                await source.aclose()

    async def test_keeps_redirects_and_limits_when_proxy_is_used(self) -> None:
        """Given redirect or oversized JSON; When polling; Then retain the single-page policy."""
        with proxy_https_server() as server:
            async with asyncio.timeout(5), socks5_proxy(aliases=(DOMAIN,)) as proxy:
                for reply, code in (
                    (HttpResponse(status=302, headers=(("Location", server.url + "/target"),)),
                     "response"), (HttpResponse(body=b"[] "), "limit"),
                ):
                    source = PolymarketTop10Source(
                        PolymarketSettings(proxy=proxy_settings(proxy),
                                           max_decoded_response_bytes=2),
                        endpoint=server.url.replace("127.0.0.1", DOMAIN) + "/events",
                    )
                    server.enqueue(reply)
                    try:
                        with (patch("ssl.create_default_context", return_value=server.ssl_context),
                              self.assertRaises(SourceError) as failure):
                            await source.fetch(None)
                        self.assertEqual(failure.exception.code, code)
                    finally:
                        await source.aclose()
                self.assertEqual(server.records.qsize(), 2)
                self.assertEqual(proxy.connection_count, 2)

    def test_rejects_injected_client_when_proxy_is_required(self) -> None:
        """Given a client factory; When proxy policy is set; Then prohibit bypassing it."""
        with self.assertRaises(SourceError):
            PolymarketTop10Source(PolymarketSettings(proxy=Socks5Proxy("127.0.0.1", 1)),
                                 client_factory=httpx.AsyncClient)

    async def test_drains_fetch_when_cancelled_through_proxy(self) -> None:
        """Given pending HTTPS headers; When cancelled; Then drain the source and tunnel."""
        async with (
            asyncio.timeout(5), proxy_tls_origin() as server,
            socks5_proxy(aliases=(DOMAIN,)) as proxy,
        ):
            server.release.clear()
            source = PolymarketTop10Source(
                PolymarketSettings(proxy=proxy_settings(proxy)), endpoint=server.url + "/events",
            )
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
            source = PolymarketTop10Source(PolymarketSettings(proxy=proxy.settings))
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
            source = PolymarketTop10Source(PolymarketSettings(
                proxy=proxy.settings, timeout_seconds=0.03,
            ))
            try:
                with self.assertRaises(SourceError) as failure:
                    await source.fetch(None)
                self.assertEqual(failure.exception.code, "request")
                await proxy.disconnected.wait()
            finally:
                await source.aclose()
