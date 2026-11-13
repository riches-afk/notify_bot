import asyncio
import math
import socket
from asyncio import open_connection
from collections.abc import Iterable
from sys import exception
from typing import override

import httpcore
from python_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError, ProxyType
from python_socks.async_.asyncio import Proxy

from relay_engine.domain.network import Socks5Proxy
from relay_engine.sources.http_cleanup import settle
from relay_engine.sources.http_proxy_stream import AsyncioProxyStream, remaining


async def _open_stream(sock: socket.socket, deadline: float) -> AsyncioProxyStream:
    reader, writer = await open_connection(sock=sock, limit=16384)
    return AsyncioProxyStream(reader, writer, deadline)


async def _abandon_adoption(task: asyncio.Task[AsyncioProxyStream], sock: socket.socket) -> None:
    await asyncio.gather(task, return_exceptions=True)
    if task.cancelled() or task.exception() is not None:
        sock.close()
    else:
        await task.result().aclose()


async def _adopt_socket(sock: socket.socket, deadline: float) -> AsyncioProxyStream:
    task = asyncio.create_task(_open_stream(sock, deadline))
    transferred = False
    try:
        async with asyncio.timeout_at(deadline):
            stream = await asyncio.shield(task)
        remaining(deadline)
        transferred = True
        return stream
    finally:
        if not transferred:
            primary = exception()
            await settle(asyncio.create_task(_abandon_adoption(task, sock)), primary)


class SocksProxyBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, settings: Socks5Proxy) -> None:
        self._settings = settings

    @override
    async def connect_tcp(
        self, host: str, port: int, timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        seconds = 60.0 if timeout is None else timeout
        deadline = asyncio.get_running_loop().time() + seconds
        if local_address is not None or (socket_options is not None and tuple(socket_options)):
            raise httpcore.UnsupportedProtocol("Source HTTP proxy binding is unsupported")
        if not math.isfinite(seconds):
            raise httpcore.ConnectTimeout("Source HTTP connection needs a finite timeout")
        username, password = (None, None) if self._settings.auth is None else self._settings.auth
        proxy = Proxy(
            proxy_type=ProxyType.SOCKS5, host=self._settings.host, port=self._settings.port,
            username=username, password=password, rdns=True,
        )
        try:
            sock = await proxy.connect(dest_host=host, dest_port=port, timeout=remaining(deadline))
            return await _adopt_socket(sock, deadline)
        except (ProxyTimeoutError, TimeoutError):
            raise httpcore.ConnectTimeout("Source HTTP connection timed out") from None
        except (ProxyConnectionError, OSError):
            raise httpcore.ConnectError("Source HTTP proxy connection failed") from None
        except (ProxyError, UnicodeError):
            raise httpcore.ProxyError("Source HTTP proxy negotiation failed") from None

    @override
    async def connect_unix_socket(
        self, path: str, timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.UnsupportedProtocol("Source HTTP proxy requires TCP")

    @override
    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
