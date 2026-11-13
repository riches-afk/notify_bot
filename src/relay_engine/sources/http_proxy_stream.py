import asyncio
import ssl
from sys import exception
from typing import Final, override

import httpcore

from relay_engine.sources.http_cleanup import settle

_READ_BYTES: Final = 16384


def remaining(deadline: float) -> float:
    seconds = deadline - asyncio.get_running_loop().time()
    if seconds <= 0:
        raise httpcore.ConnectTimeout("Source HTTP connection timed out")
    return seconds


class AsyncioProxyStream(httpcore.AsyncNetworkStream):
    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, deadline: float,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._deadline = deadline
        self._read_task: asyncio.Task[bytes] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._buffer = b""
        self._eof = False

    def _start_read(self) -> None:
        if self._read_task is None and not self._eof and not self._buffer:
            self._read_task = asyncio.create_task(self._reader.read(_READ_BYTES))

    @override
    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        succeeded = False
        try:
            if max_bytes == 0:
                succeeded = True
                return b""
            self._start_read()
            if self._read_task is not None and not self._buffer:
                async with asyncio.timeout(timeout):
                    self._buffer = await asyncio.shield(self._read_task)
                self._read_task = None
                self._eof = not self._buffer
            data, self._buffer = self._buffer[:max_bytes], self._buffer[max_bytes:]
            self._start_read()
            succeeded = True
            return data
        except TimeoutError:
            raise httpcore.ReadTimeout("Source HTTP read timed out") from None
        except OSError:
            raise httpcore.ReadError("Source HTTP read failed") from None
        finally:
            if not succeeded:
                await self.aclose()

    @override
    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        succeeded = False
        try:
            async with asyncio.timeout(timeout):
                self._writer.write(buffer)
                await self._writer.drain()
            succeeded = True
        except TimeoutError:
            raise httpcore.WriteTimeout("Source HTTP write timed out") from None
        except OSError:
            raise httpcore.WriteError("Source HTTP write failed") from None
        finally:
            if not succeeded:
                await self.aclose()

    @override
    async def start_tls(
        self, ssl_context: ssl.SSLContext, server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        succeeded = False
        try:
            seconds = remaining(self._deadline)
            async with asyncio.timeout_at(self._deadline):
                await self._writer.start_tls(
                    ssl_context, server_hostname=server_hostname, ssl_handshake_timeout=seconds,
                )
            self._start_read()
            succeeded = True
            return self
        except TimeoutError:
            raise httpcore.ConnectTimeout("Source HTTP connection timed out") from None
        except OSError:
            raise httpcore.ConnectError("Source HTTP TLS connection failed") from None
        finally:
            if not succeeded:
                await self.aclose()

    @override
    async def aclose(self) -> None:
        primary = exception()
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close())
        await settle(self._close_task, primary)

    async def _close(self) -> None:
        self._writer.transport.abort()
        try:
            try:
                if self._read_task is not None:
                    self._read_task.cancel()
                    await asyncio.gather(self._read_task, return_exceptions=True)
                    if not self._read_task.cancelled():
                        self._read_task.result()
            finally:
                primary = exception()
                await settle(asyncio.create_task(self._writer.wait_closed()), primary)
        except OSError:
            raise httpcore.ReadError("Source HTTP close failed") from None

    @override
    def get_extra_info(self, info: str) -> object:
        if info == "is_readable":
            return bool(
                self._buffer or self._eof or self._writer.is_closing()
                or self._reader.exception() is not None
                or (self._read_task is not None and self._read_task.done())
            )
        name = {
            "ssl_object": "ssl_object", "client_addr": "sockname", "server_addr": "peername",
            "socket": "socket",
        }.get(info)
        if name is None:
            return None
        value: object = self._writer.get_extra_info(name)
        return value
