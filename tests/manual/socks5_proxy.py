import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from ipaddress import ip_address
from sys import exception
from typing import Final

from tests.manual.socks5_protocol import SocksConnect as SocksConnect
from tests.manual.socks5_protocol import authenticate, read_connect, reply

_RECORD_LIMIT: Final = 64
_CONNECTION_LIMIT: Final = 16
_HANDSHAKE_TIMEOUT: Final = 2
_BUFFER_SIZE: Final = 16384


async def _drain_owned(task: asyncio.Task[None]) -> None:
    original_error = exception()
    cancellation: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as error:
            if cancellation is None:
                cancellation = error
    task.result()
    if original_error is None and cancellation is not None:
        raise cancellation


class SocksProxy:
    """Mutable TEST-ONLY connection owner with bounded, secret-free observations.

    Records retain the last 64 CONNECTs; at most 16 connections are admitted.
    connection_count is cumulative accepted TCP connections, including overflow.
    auth_failures counts rejected method/credential negotiations. closed becomes
    true only after the listener and every owned connection/task have drained.
    """

    def __init__(
        self, credentials: tuple[str, str] | None, reject: bool, aliases: tuple[str, ...],
    ) -> None:
        self.url = ""
        self.connection_count = 0
        self.auth_failures = 0
        self.io_failures = 0
        self.capacity_rejections = 0
        self.closed = False
        self._closing = False
        self._credentials = (
            None if credentials is None else (credentials[0].encode(), credentials[1].encode())
        )
        self._reject = reject
        self._aliases = frozenset(name.casefold().rstrip(".") for name in ("localhost", *aliases))
        self._requests: deque[SocksConnect] = deque(maxlen=_RECORD_LIMIT)
        self._tasks: set[asyncio.Task[None]] = set()
        self._writers: set[asyncio.StreamWriter] = set()

    @property
    def requests(self) -> tuple[SocksConnect, ...]:
        return tuple(self._requests)

    @property
    def active_connections(self) -> int:
        return len(self._tasks)

    def accept(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
        tasks: asyncio.TaskGroup,
    ) -> None:
        self.connection_count += 1
        if self._closing or len(self._tasks) >= _CONNECTION_LIMIT:
            self.capacity_rejections += 1
            writer.transport.abort()
            return
        self._writers.add(writer)
        task = tasks.create_task(self._handle(reader, writer), name="test-socks5-connection")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _loopback_host(self, request: SocksConnect) -> str | None:
        if request.atyp == 3:
            return "127.0.0.1" if request.host.casefold().rstrip(".") in self._aliases else None
        address = ip_address(request.host)
        return str(address) if address.is_loopback else None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream: asyncio.StreamWriter | None = None
        writer.transport.set_write_buffer_limits(high=_BUFFER_SIZE, low=_BUFFER_SIZE // 2)
        try:
            async with asyncio.timeout(_HANDSHAKE_TIMEOUT):
                if not await authenticate(reader, writer, self._credentials):
                    self.auth_failures += 1
                    return
                request = await read_connect(reader, writer)
                if request is None:
                    return
                self._requests.append(request)
                host = self._loopback_host(request)
                if self._reject or host is None or request.port == 0:
                    await reply(writer, 2)
                    return
                try:
                    origin, upstream = await asyncio.open_connection(
                        host, request.port, limit=_BUFFER_SIZE,
                    )
                except OSError:
                    await reply(writer, 5)
                    return
                self._writers.add(upstream)
                upstream.transport.set_write_buffer_limits(
                    high=_BUFFER_SIZE, low=_BUFFER_SIZE // 2,
                )
                await reply(writer, 0)
            async with asyncio.TaskGroup() as pumps:
                pumps.create_task(self._pump(reader, upstream), name="test-socks5-upstream")
                pumps.create_task(self._pump(origin, writer), name="test-socks5-downstream")
        except (asyncio.IncompleteReadError, ConnectionError, TimeoutError, UnicodeDecodeError):
            self.io_failures += 1
        finally:
            writers = (writer,) if upstream is None else (writer, upstream)
            await _drain_owned(asyncio.create_task(
                self._close_writers(writers), name="test-socks5-close",
            ))

    async def _close_writers(self, writers: tuple[asyncio.StreamWriter, ...]) -> None:
        for stream in writers:
            stream.close()
        for stream in writers:
            try:
                await stream.wait_closed()
            except OSError:
                self.io_failures += 1
            self._writers.discard(stream)

    async def _pump(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while data := await reader.read(_BUFFER_SIZE):
                writer.write(data)
                await writer.drain()
            if writer.can_write_eof():
                writer.write_eof()
        except OSError:
            self.io_failures += 1
            writer.close()

    async def drain(self, server: asyncio.Server) -> None:
        self._closing = True
        server.close()
        writers = tuple(self._writers)
        for writer in writers:
            writer.transport.abort()
        pending = tuple(self._tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await self._close_writers(writers)
        await server.wait_closed()
        self.closed = True


@asynccontextmanager
async def socks5_proxy(
    *, credentials: tuple[str, str] | None = None, reject: bool = False,
    aliases: tuple[str, ...] = (),
) -> AsyncIterator[SocksProxy]:
    """Serve loopback-only SOCKS5; explicit aliases map directly to 127.0.0.1.

    The URL never includes credentials. No arbitrary hostname is resolved.
    Authentication/CONNECT have one two-second deadline; idle tunnels last until
    peer closure or context exit, which cancels and physically drains all work.
    """
    fixture = SocksProxy(credentials, reject, aliases)
    async with AsyncExitStack() as resources:
        tasks = await resources.enter_async_context(asyncio.TaskGroup())
        server = await asyncio.start_server(
            lambda reader, writer: fixture.accept(reader, writer, tasks),
            "127.0.0.1", 0, limit=_BUFFER_SIZE, backlog=4,
        )
        fixture.url = f"socks5://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        try:
            yield fixture
        finally:
            cleanup = asyncio.create_task(fixture.drain(server), name="test-socks5-drain")
            await _drain_owned(cleanup)
            await resources.aclose()
