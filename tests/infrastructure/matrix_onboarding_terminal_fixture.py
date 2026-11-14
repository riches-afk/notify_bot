import asyncio
import os
import pty
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import TextIO


@dataclass(frozen=True, slots=True)
class TerminalPair:
    master: int
    input: TextIO
    output: TextIO

    def send(self, value: bytes) -> None:
        assert os.write(self.master, value) == len(value)

    def drain(self) -> bytes:
        chunks: list[bytes] = []
        while True:
            try:
                chunks.append(os.read(self.master, 65536))
            except BlockingIOError:
                return b"".join(chunks)

    async def receive(self) -> bytes:
        loop = asyncio.get_running_loop()
        ready = loop.create_future()

        def readable() -> None:
            if not ready.done():
                ready.set_result(None)

        loop.add_reader(self.master, readable)
        try:
            async with asyncio.timeout(3):
                await ready
            return self.drain()
        finally:
            loop.remove_reader(self.master)


@contextmanager
def terminal_pair() -> Iterator[TerminalPair]:
    with ExitStack() as stack:
        master, slave = pty.openpty()
        stack.callback(os.close, master)
        stack.callback(os.close, slave)
        os.set_blocking(master, False)
        input_stream = stack.enter_context(os.fdopen(slave, "r", encoding="utf-8", closefd=False))
        output_stream = stack.enter_context(os.fdopen(slave, "w", encoding="utf-8", closefd=False))
        yield TerminalPair(master, input_stream, output_stream)


async def turn() -> None:
    ready = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(ready.set_result, None)
    await ready
