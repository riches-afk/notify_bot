import asyncio
import threading

from relay_engine.domain.errors import ValueConstraintError


class StageGate:
    """Publish monotonically; the caller must confirm durable engine drain before release."""

    def __init__(self, available: int = 1000) -> None:
        self._validate(available)
        self._available = available
        self._closed = False
        self._lock = threading.Lock()
        self._waiters: dict[asyncio.Event, asyncio.AbstractEventLoop] = {}
        self.blocked = threading.Event()

    @staticmethod
    def _validate(available: int) -> None:
        if type(available) is not int or not 0 <= available <= 5000:
            raise ValueConstraintError("stage boundary must be an integer in 0..5000")

    @property
    def available(self) -> int:
        with self._lock:
            return self._available

    @property
    def waiter_count(self) -> int:
        with self._lock:
            return len(self._waiters)

    def publish_through(self, available: int) -> None:
        self._validate(available)
        with self._lock:
            if self._closed or available < self._available:
                raise ValueConstraintError("stage publication must advance an open gate")
            self._available = available
            for event, loop in self._waiters.items():
                loop.call_soon_threadsafe(event.set)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for event, loop in self._waiters.items():
                loop.call_soon_threadsafe(event.set)

    async def wait_before(self, index: int) -> bool:
        event = asyncio.Event()
        loop = asyncio.get_running_loop()
        try:
            while True:
                with self._lock:
                    if self._closed:
                        return False
                    if index < self._available:
                        return True
                    event.clear()
                    self._waiters[event] = loop
                    self.blocked.set()
                await event.wait()
        finally:
            with self._lock:
                self._waiters.pop(event, None)
