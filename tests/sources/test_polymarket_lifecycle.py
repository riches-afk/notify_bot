import asyncio
import logging
from unittest import IsolatedAsyncioTestCase

import httpx

from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.source_runner_fixture import turn
from tests.sources.http_fixture import HttpResponse, ResponseGate, https_server
from tests.sources.polymarket_fixture import CloseGateStream, polymarket_source


class PolymarketLifecycleTests(IsolatedAsyncioTestCase):
    async def test_stays_lazy_when_closed_without_fetch(self) -> None:
        """Given an unused Source; When closed twice; Then create no HTTP client."""
        def forbidden_client() -> httpx.AsyncClient:
            raise AssertionError("HTTP allocation must remain lazy")

        source = PolymarketTop10Source(PolymarketSettings(), client_factory=forbidden_client)
        await source.aclose()
        await source.aclose()
        with self.assertRaises(SourceError):
            await source.fetch(None)

    async def test_uses_fixed_endpoint_when_only_client_transport_is_injected(self) -> None:
        """Given default endpoint configuration; When fetching offline; Then keep production URL."""
        requests: list[httpx.Request] = []

        def handle(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, content=b"[]")

        source = PolymarketTop10Source(
            PolymarketSettings(), client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(handle), trust_env=False,
            ),
        )
        try:
            await source.fetch(None)
        finally:
            await source.aclose()
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].method, "GET")
        self.assertEqual(str(requests[0].url.copy_with(query=None)),
                         "https://gamma-api.polymarket.com/events")

    async def test_drains_response_when_cleanup_is_repeatedly_cancelled(self) -> None:
        """Given response cleanup blocked; When cancelled repeatedly; Then drain before exit."""
        for fail in (False, True):
            release = asyncio.Event()
            stream = CloseGateStream(release, fail=fail)

            def handle(
                request: httpx.Request, stream: CloseGateStream = stream,
            ) -> httpx.Response:
                return httpx.Response(503, stream=stream)

            source = PolymarketTop10Source(
                PolymarketSettings(), client_factory=lambda: httpx.AsyncClient(
                    transport=httpx.MockTransport(handle), trust_env=False,
                ),
            )
            fetching = asyncio.create_task(source.fetch(None))
            try:
                await asyncio.wait_for(stream.started.wait(), 2)
                for _ in range(3):
                    fetching.cancel()
                    await turn()
                    self.assertFalse(fetching.done())
                release.set()
                if fail:
                    with self.assertRaises(SourceError) as raised:
                        await fetching
                    self.assertEqual(raised.exception.code, "request")
                    self.assertNotIn("private-close", str(raised.exception))
                else:
                    with self.assertRaises(asyncio.CancelledError):
                        await fetching
                self.assertTrue(stream.finished.is_set())
            finally:
                release.set()
                await asyncio.gather(fetching, return_exceptions=True)
                await source.aclose()

    async def test_drains_client_when_close_is_repeatedly_cancelled(self) -> None:
        """Given blocked SDK cleanup; When repeatedly cancelled; Then finish physical close."""
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class GatedClient(httpx.AsyncClient):
            async def aclose(self) -> None:
                entered.set()
                await release.wait()
                await super().aclose()
                finished.set()

        with https_server() as server:
            server.enqueue(HttpResponse(body=b"[]"))
            source = PolymarketTop10Source(
                PolymarketSettings(), endpoint=server.url + "/events",
                client_factory=lambda: GatedClient(verify=server.ssl_context, trust_env=False),
            )
            await source.fetch(None)
            closing = asyncio.create_task(source.aclose())
            try:
                await asyncio.wait_for(entered.wait(), 2)
                for _ in range(3):
                    closing.cancel()
                    await turn()
                    self.assertFalse(closing.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await closing
            self.assertTrue(finished.is_set())

    async def test_fails_once_when_real_wire_read_times_out(self) -> None:
        """Given a stalled HTTPS response; When read times out; Then fail without a retry."""
        gate = ResponseGate()
        with https_server() as server:
            server.enqueue(HttpResponse(body=b"[]", gate=gate))
            try:
                async with polymarket_source(server, PolymarketSettings(
                    timeout_seconds=0.1,
                )) as source:
                    with self.assertRaises(SourceError) as raised:
                        await source.fetch(None)
                    self.assertEqual(raised.exception.code, "request")
                    self.assertEqual(server.records.qsize(), 1)
            finally:
                gate.release.set()

    async def test_hides_http_sdk_logs_when_private_response_is_invalid(self) -> None:
        """Given debug SDK emitters; When private data fails parsing; Then expose only safe logs."""
        logger = logging.getLogger("httpx")
        level = logger.level
        with https_server() as server, self.assertLogs(level="DEBUG") as logs:
            logger.setLevel(logging.DEBUG)
            try:
                server.enqueue(HttpResponse(body=b"private-payload"))
                async with polymarket_source(server) as source:
                    with self.assertRaises(SourceError):
                        await source.fetch(None)
                logging.getLogger("relay.test").warning("outside-marker")
            finally:
                logger.setLevel(level)
        output = "\n".join(logs.output)
        self.assertNotIn(server.url, output)
        self.assertNotIn("private-payload", output)
        self.assertIn("outside-marker", output)
