import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from sys import exception
from typing import override

import httpcore
import httpx
from httpcore import AsyncConnectionPool

from relay_engine.domain.network import Socks5Proxy
from relay_engine.sources.http_cleanup import settle
from relay_engine.sources.http_proxy_backend import SocksProxyBackend


@contextmanager
def _httpcore_errors() -> Iterator[None]:
    try:
        yield
    except httpcore.ConnectTimeout:
        raise httpx.ConnectTimeout("Source HTTP connection timed out") from None
    except httpcore.ReadTimeout:
        raise httpx.ReadTimeout("Source HTTP read timed out") from None
    except httpcore.WriteTimeout:
        raise httpx.WriteTimeout("Source HTTP write timed out") from None
    except httpcore.PoolTimeout:
        raise httpx.PoolTimeout("Source HTTP pool timed out") from None
    except httpcore.TimeoutException:
        raise httpx.TimeoutException("Source HTTP operation timed out") from None
    except httpcore.ConnectError:
        raise httpx.ConnectError("Source HTTP connection failed") from None
    except httpcore.ReadError:
        raise httpx.ReadError("Source HTTP read failed") from None
    except httpcore.WriteError:
        raise httpx.WriteError("Source HTTP write failed") from None
    except httpcore.NetworkError:
        raise httpx.NetworkError("Source HTTP network operation failed") from None
    except httpcore.LocalProtocolError:
        raise httpx.LocalProtocolError("Source HTTP request protocol failed") from None
    except httpcore.RemoteProtocolError:
        raise httpx.RemoteProtocolError("Source HTTP response protocol failed") from None
    except httpcore.ProtocolError:
        raise httpx.ProtocolError("Source HTTP protocol failed") from None
    except httpcore.ProxyError:
        raise httpx.ProxyError("Source HTTP proxy negotiation failed") from None
    except httpcore.UnsupportedProtocol:
        raise httpx.UnsupportedProtocol("Source HTTP protocol is unsupported") from None


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, response: httpcore.Response) -> None:
        self._response = response
        self._close_task: asyncio.Task[None] | None = None

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        with _httpcore_errors():
            async for chunk in self._response.aiter_stream():
                yield chunk

    @override
    async def aclose(self) -> None:
        primary = exception()
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._response.aclose())
        with _httpcore_errors():
            await settle(self._close_task, primary)


class SocksProxyTransport(httpx.AsyncBaseTransport):
    def __init__(self, proxy: Socks5Proxy) -> None:
        self._pool = AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=True, trust_env=False),
            network_backend=SocksProxyBackend(proxy), max_connections=1,
            max_keepalive_connections=1, keepalive_expiry=5,
            http1=True, http2=False, retries=0,
        )
        self._close_task: asyncio.Task[None] | None = None

    @override
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        assert isinstance(request.stream, httpx.AsyncByteStream)
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme, host=request.url.raw_host,
                port=request.url.port, target=request.url.raw_path,
            ),
            headers=request.headers.raw, content=request.stream, extensions=request.extensions,
        )
        with _httpcore_errors():
            response = await self._pool.handle_async_request(core_request)
        return httpx.Response(
            status_code=response.status, headers=response.headers,
            stream=_ResponseStream(response), extensions=response.extensions,
        )

    @override
    async def aclose(self) -> None:
        primary = exception()
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._pool.aclose())
        with _httpcore_errors():
            await settle(self._close_task, primary)
