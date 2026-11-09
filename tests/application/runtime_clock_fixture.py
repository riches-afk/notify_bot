import asyncio
from dataclasses import dataclass, field

from relay_engine.application.runtime_support import RuntimeSettings


@dataclass(frozen=True, slots=True)
class Interval:
    seconds: float
    release: asyncio.Event = field(default_factory=asyncio.Event)


class ManualClock:
    def __init__(self) -> None:
        self.now = 1_800_000_000_000
        self.elapsed = 0.0
        self.boot = 123_000_000_000
        self.heartbeats: asyncio.Queue[Interval] = asyncio.Queue()
        self.retentions: asyncio.Queue[Interval] = asyncio.Queue()

    def settings(self) -> RuntimeSettings:
        return RuntimeSettings(
            clock=lambda: self.now, boottime=lambda: self.boot,
            monotonic=lambda: self.elapsed, wait=self.wait,
        )

    def advance(self, interval: Interval) -> None:
        self.elapsed += interval.seconds
        self.now += int(interval.seconds * 1000)
        self.boot += int(interval.seconds * 1_000_000_000)
        interval.release.set()

    async def wait(self, wake: asyncio.Event, seconds: float) -> None:
        interval = Interval(seconds)
        queue = self.heartbeats if seconds == 5 else self.retentions
        queue.put_nowait(interval)
        timer = asyncio.create_task(interval.release.wait())
        stopped = asyncio.create_task(wake.wait())
        try:
            await asyncio.wait((timer, stopped), return_when=asyncio.FIRST_COMPLETED)
        finally:
            timer.cancel()
            stopped.cancel()
            await asyncio.gather(timer, stopped, return_exceptions=True)
