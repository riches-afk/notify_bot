import asyncio
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from functools import partial
from typing import Final
from unittest.mock import patch
from urllib.parse import urlsplit

from websockets.asyncio.server import ServerConnection

from relay_engine.domain.network import Socks5Proxy
from tests.manual.socks5_proxy import SocksProxy
from tests.sources.http_fixture import HttpsServer, https_server
from tests.sources.tls_fixture import tls_certificate
from tests.sources.ws_fixture import RequestHook, WssServer, wss_server

DOMAIN: Final = "proxy-target.invalid"
AUTH: Final = ("proxy-user:@/?#%[]", "proxy-password:@/?#%[]")


@dataclass(frozen=True, slots=True)
class StalledProxy:
    settings: Socks5Proxy
    entered: asyncio.Event
    disconnected: asyncio.Event


@asynccontextmanager
async def stalled_proxy() -> AsyncIterator[StalledProxy]:
    entered, disconnected = asyncio.Event(), asyncio.Event()
    connections: list[asyncio.Task[None]] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.read(4096)
            entered.set()
            await reader.read(4096)
        finally:
            writer.close()
            await writer.wait_closed()
            disconnected.set()

    async with asyncio.TaskGroup() as tasks:
        def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            connections.append(tasks.create_task(handle(reader, writer)))

        async with await asyncio.start_server(accept, "127.0.0.1", 0) as server:
            try:
                yield StalledProxy(Socks5Proxy("127.0.0.1", server.sockets[0].getsockname()[1]),
                                   entered, disconnected)
            finally:
                for task in connections:
                    task.cancel()


@dataclass(frozen=True, slots=True)
class ProxyTlsOrigin:
    url: str
    ssl_context: ssl.SSLContext
    entered: asyncio.Event
    release: asyncio.Event
    disconnected: asyncio.Event


@asynccontextmanager
async def proxy_tls_origin() -> AsyncIterator[ProxyTlsOrigin]:
    entered, release, disconnected = asyncio.Event(), asyncio.Event(), asyncio.Event()
    release.set()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(2):
                await reader.readuntil(b"\r\n\r\n")
                entered.set()
                await release.wait()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n[]")
                await writer.drain()
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError, TimeoutError):
            disconnected.set()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, ssl.SSLError):
                disconnected.set()

    with tls_certificate(dns_names=(DOMAIN,)) as tls:
        async with asyncio.TaskGroup() as tasks:
            def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                tasks.create_task(handle(reader, writer))

            async with await asyncio.start_server(
                accept, "127.0.0.1", 0, ssl=tls.server_context,
            ) as server:
                port = server.sockets[0].getsockname()[1]
                try:
                    yield ProxyTlsOrigin(f"https://{DOMAIN}:{port}", tls.client_context,
                                         entered, release, disconnected)
                finally:
                    release.set()


def proxy_settings(proxy: SocksProxy, auth: tuple[str, str] | None = None) -> Socks5Proxy:
    port = urlsplit(proxy.url).port
    assert port is not None
    return Socks5Proxy("127.0.0.1", port, auth)


@contextmanager
def proxy_https_server() -> Iterator[HttpsServer]:
    with (
        patch("tests.sources.http_fixture.tls_certificate",
              partial(tls_certificate, dns_names=(DOMAIN,))),
        https_server() as server,
    ):
        yield server


@asynccontextmanager
async def proxy_wss_server(
    handler: Callable[[ServerConnection], Awaitable[None]], *,
    process_request: RequestHook | None = None,
) -> AsyncIterator[WssServer]:
    with patch("tests.sources.ws_fixture.tls_certificate",
               partial(tls_certificate, dns_names=(DOMAIN,))):
        async with wss_server(handler, process_request=process_request) as server:
            yield replace(server, url=server.url.replace("127.0.0.1", DOMAIN))
