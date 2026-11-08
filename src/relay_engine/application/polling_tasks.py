import asyncio
from collections.abc import Callable, Coroutine

from relay_engine.domain.errors import ValueConstraintError


async def collect[Result](
    task: asyncio.Task[Result], *, on_cancel: Callable[[], None] | None = None,
) -> asyncio.CancelledError | None:
    settled = asyncio.gather(task, return_exceptions=True)
    cancellation = None
    while not settled.done():
        try:
            await asyncio.shield(settled)
        except asyncio.CancelledError as interrupted:
            if cancellation is None:
                cancellation = interrupted
                if on_cancel is not None:
                    on_cancel()
    settled.result()
    return cancellation


class PollingTasks:
    def __init__(self, fail: Callable[[BaseException], None]) -> None:
        self.pending: set[asyncio.Task[None]] = set()
        self.callbacks: set[asyncio.Future[None]] = set()
        self._fail = fail
        self.stopping = False

    def start(
        self, operation: Coroutine[None, None, None], *, worker: bool = False,
    ) -> asyncio.Task[None]:
        task = asyncio.create_task(operation)
        self.pending.add(task)

        def finished(completed: asyncio.Task[None]) -> None:
            self.pending.discard(completed)
            if completed.cancelled():
                if not self.stopping:
                    self._fail(ValueConstraintError("polling operation was cancelled unexpectedly"))
                return
            error = completed.exception()
            if error is not None:
                self._fail(error)
            elif worker and not self.stopping:
                self._fail(ValueConstraintError("polling worker exited before stop"))

        task.add_done_callback(finished)
        return task
