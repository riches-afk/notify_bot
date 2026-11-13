import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final, Literal, assert_never
from unittest.mock import patch

from tests.manual.socks5_protocol import SocksConnect, authenticate, read_connect, reply
from tests.manual.socks5_proxy import SocksProxy, socks5_proxy
from tests.sources.proxy_fixture import DOMAIN

type Phase = Literal["method", "auth", "connect"]
type Mode = Literal["healthy", "fragment", "eof", "malformed", "refusal", "hold"]
WIRE_CANARY: Final = b"wire-error-private-canary"
IPV4_REPLY: Final = b"\x05\x00\x00\x01\x7f\x00\x00\x01\x01\xbb"
DOMAIN_REPLY: Final = b"\x05\x00\x00\x03\x09localhost\x01\xbb"
IPV6_REPLY: Final = b"\x05\x00\x00\x04" + bytes(15) + b"\x01\x01\xbb"


@dataclass(frozen=True, slots=True)
class WireCase:
    phase: Phase = "method"
    mode: Mode = "healthy"
    connect_reply: bytes = IPV4_REPLY
    split_at: int = 1


class SocksWireFaults:
    """Mutable test-only reply controls; the existing proxy owns parsing and tunnels."""

    def __init__(self, case: WireCase) -> None:
        self.case = case
        self.entered = asyncio.Event()
        self.peer_closed = asyncio.Event()
        self.fragments: deque[bytes] = deque(maxlen=64)

    async def _emit(self, writer: asyncio.StreamWriter, payload: bytes) -> None:
        match self.case.mode:
            case "healthy":
                writer.write(payload)
                await writer.drain()
            case "fragment":
                first, remainder = payload[:self.case.split_at], payload[self.case.split_at:]
                assert first and remainder
                self.fragments.append(first)
                writer.write(first)
                await writer.drain()
                self.entered.set()
                release = asyncio.Event()
                # A deliberate wire split, not a wait for asynchronous work to settle.
                timer = asyncio.get_running_loop().call_later(0.05, release.set)
                try:
                    await release.wait()
                finally:
                    timer.cancel()
                self.fragments.append(remainder)
                writer.write(remainder)
                await writer.drain()
            case "eof":
                writer.write_eof()
                self.entered.set()
            case "hold":
                self.entered.set()
            case "malformed":
                writer.write(b"\x04\x00" + WIRE_CANARY)
                await writer.drain()
                self.entered.set()
            case "refusal":
                refused = {
                    "method": b"\x05\xff", "auth": b"\x01\x01",
                    "connect": b"\x05\x02\x00\x01" + bytes(6),
                }
                writer.write(refused[self.case.phase])
                await writer.drain()
                self.entered.set()
            case unreachable:
                assert_never(unreachable)

    async def _observe_closed(self, reader: asyncio.StreamReader) -> None:
        try:
            data = await reader.read(4096)
        except ConnectionResetError:
            data = b""
        assert data == b"", "client did not physically close negotiation"
        self.peer_closed.set()

    async def authenticate(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
        credentials: tuple[bytes, bytes] | None,
    ) -> bool:
        original_write, original_drain = writer.write, writer.drain
        buffered = bytearray()
        response_number = 0

        async def flush() -> None:
            nonlocal response_number
            response_number += 1
            payload = bytes(buffered)
            buffered.clear()
            selected = {"method": 1, "auth": 2, "connect": 0}[self.case.phase]
            with (patch.object(writer, "write", original_write),
                  patch.object(writer, "drain", original_drain)):
                if response_number != selected:
                    writer.write(payload)
                    await writer.drain()
                    return
                await self._emit(writer, payload)
                match self.case.mode:
                    case "healthy" | "fragment":
                        return
                    case "eof" | "malformed" | "refusal" | "hold":
                        await self._observe_closed(reader)
                    case unreachable:
                        assert_never(unreachable)

        with (patch.object(writer, "write", buffered.extend),
              patch.object(writer, "drain", flush)):
            return await authenticate(reader, writer, credentials)

    async def read_connect(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
    ) -> SocksConnect | None:
        request = await read_connect(reader, writer)
        match self.case.phase:
            case "method" | "auth":
                return request
            case "connect":
                match self.case.mode:
                    case "healthy" | "fragment":
                        return request
                    case "eof" | "malformed" | "refusal" | "hold":
                        await self._emit(writer, self.case.connect_reply)
                        await self._observe_closed(reader)
                        return None
                    case unreachable:
                        assert_never(unreachable)
            case unreachable:
                assert_never(unreachable)

    async def reply(self, writer: asyncio.StreamWriter, status: int) -> None:
        match self.case.phase:
            case "method" | "auth":
                await reply(writer, status)
            case "connect":
                assert status == 0, "fragmentation requires a reachable loopback origin"
                await self._emit(writer, self.case.connect_reply)
            case unreachable:
                assert_never(unreachable)


async def drain_connections(proxy: SocksProxy) -> None:
    tasks = tuple(proxy._tasks)
    async with asyncio.timeout(1):
        if tasks:
            await asyncio.wait(tasks)
        for task in tasks:
            task.result()
    assert proxy.active_connections == 0


@asynccontextmanager
async def wire_proxy(
    controls: SocksWireFaults, auth: tuple[str, str] | None,
) -> AsyncIterator[SocksProxy]:
    with (
        patch("tests.manual.socks5_proxy.authenticate", controls.authenticate),
        patch("tests.manual.socks5_proxy.read_connect", controls.read_connect),
        patch("tests.manual.socks5_proxy.reply", controls.reply),
    ):
        async with socks5_proxy(credentials=auth, aliases=(DOMAIN,)) as proxy:
            yield proxy
    assert proxy.closed
    assert proxy.active_connections == 0
