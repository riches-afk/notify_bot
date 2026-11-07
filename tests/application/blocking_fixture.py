import asyncio
import threading

from relay_engine.domain.models import SendResult


async def turn() -> None:
    ready = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(ready.set_result, None)
    await ready


class BlockingOperation:
    def __init__(self, *, fails: bool = False) -> None:
        self.loop = asyncio.get_running_loop()
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.fails = fails
        self.calls = 0

    def __call__(self) -> SendResult:
        self.calls += 1
        self.loop.call_soon_threadsafe(self.entered.set)
        if not self.release.wait(5):
            raise TimeoutError("test worker gate timed out")
        if self.fails:
            raise LookupError("synthetic worker defect")
        return SendResult()
