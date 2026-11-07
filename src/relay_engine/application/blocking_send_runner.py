import asyncio
from collections.abc import Callable
from concurrent.futures import Future as PhysicalFuture
from concurrent.futures import ThreadPoolExecutor

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import SendResult
from relay_engine.infrastructure.sdk_logging import sdk_worker_scope


class ExecutorBlockingSendRunner:
    def __init__(self, concurrency: int) -> None:
        if type(concurrency) is not int or concurrency <= 0:
            raise ValueConstraintError("runner concurrency must be a positive integer")
        self._executor = ThreadPoolExecutor(max_workers=concurrency)
        self._concurrency = concurrency
        self._active: dict[PhysicalFuture[SendResult], asyncio.Future[SendResult]] = {}
        self._closed = False

    async def run(self, operation: Callable[[], SendResult]) -> SendResult:
        if self._closed:
            raise ValueConstraintError("blocking runner is closed")
        if len(self._active) >= self._concurrency:
            raise ValueConstraintError("blocking runner capacity is exhausted")

        def execute() -> SendResult:
            with sdk_worker_scope():
                return operation()

        physical = self._executor.submit(execute)
        wrapped = asyncio.wrap_future(physical)
        self._active[physical] = wrapped
        settled = asyncio.gather(wrapped, return_exceptions=True)
        try:
            await asyncio.shield(settled)
            return wrapped.result()
        except asyncio.CancelledError as cancellation:
            physical.cancel()
            await _drain(settled)
            raise cancellation
        finally:
            del self._active[physical]

    async def aclose(self) -> None:
        self._closed = True
        settled = asyncio.gather(*tuple(self._active.values()), return_exceptions=True)
        cancellation = await _drain(settled)
        self._executor.shutdown(wait=False)
        if cancellation is not None:
            raise cancellation


async def _drain[Result](settled: asyncio.Future[Result]) -> asyncio.CancelledError | None:
    cancellation = None
    while not settled.done():
        try:
            await asyncio.shield(settled)
        except asyncio.CancelledError as interrupted:
            if cancellation is None:
                cancellation = interrupted
    settled.result()
    return cancellation
