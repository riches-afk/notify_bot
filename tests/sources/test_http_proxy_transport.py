import asyncio
from collections.abc import AsyncIterator
from typing import override
from unittest.mock import patch

import httpcore
import httpx
import pytest

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.manual.socks5_proxy import socks5_proxy
from tests.sources.http_proxy_test_support import FalsyFatal, checkpoint, keepalive_origin
from tests.sources.proxy_fixture import DOMAIN, proxy_settings
from tests.sources.proxy_source_fixture import SOURCE_KINDS, SourceKind, make_source, wire_response
from tests.sources.test_http_poll_cleanup import FailingCloseStream


@pytest.mark.parametrize("kind", SOURCE_KINDS)
def test_reuses_one_tunnel_when_two_verified_requests_complete(kind: SourceKind) -> None:
    async def scenario() -> None:
        # Given a real TLS HTTP/1.1 keepalive origin and the actual Source's client.
        async with asyncio.timeout(5), keepalive_origin() as origin, socks5_proxy(
            aliases=(DOMAIN,),
        ) as proxy:
            origin.body = wire_response(kind).body
            source = make_source(kind, origin.url, proxy_settings(proxy))
            try:
                # When two explicit requests finish without a server disconnect.
                with patch("ssl.create_default_context", return_value=origin.context):
                    await source.fetch(None)
                    await source.fetch(None)
                # Then reuse the healthy TLS tunnel rather than reconnecting or resending.
                assert (origin.requests, proxy.connection_count) == (2, 1)
            finally:
                await source.aclose()

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("kind", SOURCE_KINDS)
@pytest.mark.parametrize("fatal", (False, True), ids=("cancel", "falsy-fatal"))
def test_preserves_request_primary_when_response_close_later_fails(
    kind: SourceKind, fatal: bool,
) -> None:
    async def scenario() -> None:
        # Given a body interrupted before cleanup, and a separately blocked failing close.
        entered, release = asyncio.Event(), asyncio.Event()
        original: list[BaseException] = []
        failure = FalsyFatal("original")

        class Body(FailingCloseStream):
            @override
            async def __aiter__(self) -> AsyncIterator[bytes]:
                entered.set()
                if fatal:
                    original.append(failure)
                    raise failure
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError as error:
                    original.append(error)
                    raise
                yield b"[]"

        body = Body(b"[]", release=release)

        def factory() -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, stream=body)), trust_env=False)

        source = (HttpJsonPollSource(HttpExecutionSettings("https://x", "payload", "json"),
                                     RecordingSecrets(), client_factory=factory)
                  if kind == "http_json_poll" else PolymarketTop10Source(
                      PolymarketSettings(), client_factory=factory))
        pending = asyncio.create_task(source.fetch(None))
        try:
            await entered.wait()
            # When primary request cancellation/failure is followed by cleanup cancellation.
            if not fatal:
                pending.cancel("request")
            await body.close_started.wait()
            for _ in range(3):
                pending.cancel("cleanup")
                await checkpoint()
                assert not pending.done()
            release.set()
            with pytest.raises(FalsyFatal if fatal else asyncio.CancelledError) as raised:
                await pending
            # Then preserve the request's original identity, not a later close error.
            assert raised.value is original[0]
            assert body.close_finished.is_set()
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
            await source.aclose()

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("idle_action", (b"", b"unsolicited"), ids=("eof", "bytes"))
def test_evicts_idle_tunnel_when_peer_closes_or_sends_unrequested_bytes(idle_action: bytes) -> None:
    async def scenario() -> None:
        from relay_engine.sources.http_proxy import SocksProxyTransport
        from relay_engine.sources.http_proxy_stream import AsyncioProxyStream

        # Given one completed keepalive response and a separately released idle peer action.
        async with asyncio.timeout(5), keepalive_origin(idle_action) as origin, socks5_proxy(
            aliases=(DOMAIN,),
        ) as proxy:
            with patch("ssl.create_default_context", return_value=origin.context):
                async with httpx.AsyncClient(transport=SocksProxyTransport(
                    proxy_settings(proxy)), trust_env=False,
                ) as client:
                    first = await client.get(origin.url)
                    assert first.content == b"[]"
                    origin.release.set()
                    await origin.acted.wait()
                    stream = first.extensions["network_stream"]
                    assert isinstance(stream, AsyncioProxyStream)
                    assert stream._read_task is not None
                    await asyncio.shield(stream._read_task)
                    # When the next explicit request asks the public pool for a connection.
                    assert (await client.get(origin.url)).content == b"[]"
            # Then idle bytes/EOF cannot be parsed as a new response on the stale tunnel.
            assert proxy.connection_count == 2
            assert origin.requests == 2

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("phase", ("dispatch", "body", "response_close", "pool_close"))
@pytest.mark.parametrize("core_error,httpx_error", (
    (httpcore.ConnectTimeout, httpx.ConnectTimeout),
    (httpcore.ReadError, httpx.ReadError),
    (httpcore.RemoteProtocolError, httpx.RemoteProtocolError),
    (httpcore.ProxyError, httpx.ProxyError),
))
def test_maps_public_errors_when_each_transport_surface_fails(
    phase: str, core_error: type[Exception], httpx_error: type[Exception],
) -> None:
    async def scenario() -> None:
        from relay_engine.sources.http_proxy import SocksProxyTransport

        # Given a public HTTPcore pool substitute failing at one boundary only.
        class Body:
            async def __aiter__(self) -> AsyncIterator[bytes]:
                if phase == "body":
                    raise core_error("private-sdk-detail")
                yield b"[]"

            async def aclose(self) -> None:
                if phase == "response_close":
                    raise core_error("private-sdk-detail")

        class Pool(httpcore.AsyncConnectionPool):
            @override
            async def handle_async_request(self, request: httpcore.Request) -> httpcore.Response:
                return httpcore.Response(200, content=Body()) if phase != "dispatch" else fail()

            @override
            async def aclose(self) -> None:
                if phase == "pool_close":
                    raise core_error("private-sdk-detail")

        def fail() -> httpcore.Response:
            raise core_error("private-sdk-detail")

        with patch("relay_engine.sources.http_proxy.AsyncConnectionPool", Pool):
            transport = SocksProxyTransport(Socks5Proxy("127.0.0.1", 1))
        # When crossing the selected public transport surface.
        with pytest.raises(httpx_error) as error:
            if phase == "pool_close":
                await transport.aclose()
            else:
                response = await transport.handle_async_request(httpx.Request("GET", "https://x"))
                if phase == "body":
                    await response.aread()
                else:
                    await response.aclose()
        # Then the most specific public HTTPX error contains no raw SDK detail.
        assert "private-sdk-detail" not in str(error.value)

    asyncio.run(scenario(), debug=True)
