import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import override

from tests.sources.proxy_fixture import DOMAIN
from tests.sources.tls_fixture import tls_certificate


async def checkpoint() -> None:
    ready = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(ready.set_result, None)
    await ready


class FalsyFatal(RuntimeError):
    def __bool__(self) -> bool:
        return False


class AbortTransport(asyncio.Transport):
    def __init__(self) -> None:
        self.aborts = 0

    @override
    def abort(self) -> None:
        self.aborts += 1

    @override
    def is_closing(self) -> bool:
        return self.aborts > 0


class ControlledWriter(asyncio.StreamWriter):
    def __init__(self, reader: asyncio.StreamReader) -> None:
        transport = AbortTransport()
        super().__init__(transport, asyncio.StreamReaderProtocol(reader), reader,
                         asyncio.get_running_loop())
        self.closed = asyncio.Event()
        self.close_release = asyncio.Event()
        self.close_release.set()
        self.tls_entered = asyncio.Event()
        self.tls_release = asyncio.Event()
        self.tls_release.set()
        self.close_error: BaseException | None = None
        self.tls_error: BaseException | None = None
        self.write_error: OSError | None = None
        self.handshake_timeout: float | None = None
        self.hostname: str | None = None
        self.waits = 0

    @override
    async def wait_closed(self) -> None:
        self.waits += 1
        self.closed.set()
        await self.close_release.wait()
        if self.close_error is not None:
            raise self.close_error

    @override
    async def start_tls(
        self, sslcontext: ssl.SSLContext, *, server_hostname: str | None = None,
        ssl_handshake_timeout: float | None = None, ssl_shutdown_timeout: float | None = None,
    ) -> None:
        self.handshake_timeout = ssl_handshake_timeout
        self.hostname = server_hostname
        self.tls_entered.set()
        await self.tls_release.wait()
        if self.tls_error is not None:
            raise self.tls_error

    @override
    def write(self, data: bytes | bytearray | memoryview) -> None:
        if self.write_error is not None:
            raise self.write_error

    @override
    async def drain(self) -> None:
        return

    @override
    def get_extra_info(self, name: str, default: object = None) -> object:
        return {"sockname": ("local", 1), "peername": ("proxy", 2)}.get(name, default)


@dataclass(slots=True)
class KeepaliveOrigin:
    url: str
    context: ssl.SSLContext
    idle_action: bytes | None = None
    body: bytes = b"[]"
    requests: int = 0
    connections: int = 0
    acted: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    closed: asyncio.Event = field(default_factory=asyncio.Event)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            while await reader.readuntil(b"\r\n\r\n"):
                self.requests += 1
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: "
                             + str(len(self.body)).encode() + b"\r\n\r\n" + self.body)
                await writer.drain()
                if self.connections == 1 and self.idle_action is not None:
                    await self.release.wait()
                    if self.idle_action:
                        writer.write(self.idle_action)
                        await writer.drain()
                    else:
                        writer.close()
                    self.acted.set()
        except (asyncio.IncompleteReadError, OSError):
            self.closed.set()
        finally:
            writer.transport.abort()
            try:
                await writer.wait_closed()
            except OSError:
                self.closed.set()


@asynccontextmanager
async def keepalive_origin(idle_action: bytes | None = None) -> AsyncIterator[KeepaliveOrigin]:
    with tls_certificate(dns_names=(DOMAIN,)) as tls:
        origin = KeepaliveOrigin("", tls.client_context, idle_action)
        async with asyncio.TaskGroup() as tasks, await asyncio.start_server(
            lambda reader, writer: tasks.create_task(origin.handle(reader, writer)),
            "127.0.0.1", 0, ssl=tls.server_context,
        ) as server:
            origin.url = f"https://{DOMAIN}:{server.sockets[0].getsockname()[1]}"
            try:
                yield origin
            finally:
                origin.release.set()
