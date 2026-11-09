import asyncio
import sys
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING

from relay_engine.application.polling_tasks import collect
from relay_engine.domain.errors import ValueConstraintError

if TYPE_CHECKING:
    from relay_engine.application.polling_session import PollingSession


class RuntimeTasks:
    def __init__(self, stop: Callable[[], None]) -> None:
        self.error: BaseException | None = None
        self.session: PollingSession | None = None
        self._stop = stop

    def fail(self, error: BaseException) -> None:
        if self.error is None:
            observed = self.session.observation.error if self.session is not None else None
            self.error = error if observed is None else observed
            self._stop()

    def capture(self, completed: bool) -> None:
        if not completed:
            error = sys.exception()
            if error is not None and not isinstance(error, asyncio.CancelledError):
                self.fail(error)

    def start(self, operation: Coroutine[None, None, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(operation)

        def finished(completed: asyncio.Task[None]) -> None:
            if completed.cancelled():
                self.fail(ValueConstraintError("runtime service was cancelled unexpectedly"))
            else:
                error = completed.exception()
                if error is not None:
                    self.fail(error)

        task.add_done_callback(finished)
        return task

    async def drain(self, task: asyncio.Task[None]) -> None:
        cancellation = await collect(task, on_cancel=self._stop)
        if task.cancelled():
            self.fail(ValueConstraintError("runtime service was cancelled unexpectedly"))
        else:
            error = task.exception()
            if error is not None:
                self.fail(error)
        if cancellation is not None and self.error is None:
            raise cancellation

    async def finish(self, operation: Coroutine[None, None, None]) -> None:
        await self.drain(self.start(operation))
