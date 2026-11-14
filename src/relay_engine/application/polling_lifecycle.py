import asyncio
from asyncio import wait
from collections.abc import Coroutine

from relay_engine.application.delivery_dispatcher import DeliveryDispatcher
from relay_engine.application.lifecycle_diagnostics import LifecycleDiagnostics
from relay_engine.application.polling_tasks import PollingTasks, collect
from relay_engine.application.routing_worker import RoutingWorker
from relay_engine.application.source_runner import SourceRunner
from relay_engine.application.ws_supervisor import WebSocketSupervisor
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.scheduler import PollingScheduler

type _SourceOwner = SourceRunner | WebSocketSupervisor


class PollingLifecycle:
    def __init__(
        self, tasks: PollingTasks, scheduler: PollingScheduler, *, router: RoutingWorker,
        dispatcher: DeliveryDispatcher, sources: tuple[_SourceOwner, ...], grace_seconds: float,
        diagnostics: DiagnosticObserver | None = None,
    ) -> None:
        self.tasks = tasks
        self.scheduler = scheduler
        self.router = router
        self.dispatcher = dispatcher
        self.sources = sources
        self.grace_seconds = grace_seconds
        self.stopped = asyncio.Event()
        self.started = False
        self.monitor: asyncio.Task[None] | None = None
        self.error: BaseException | None = None
        self._closing: asyncio.Task[None] | None = None
        self._dispatch_close: asyncio.Task[None] | None = None
        self._deadline = 0.0
        self._diagnostics = LifecycleDiagnostics(
            diagnostics, clock=lambda: asyncio.get_running_loop().time(),
        )

    def fail(self, error: BaseException) -> None:
        if self.error is None:
            self.error = error
        self.stop()

    def stop(self) -> None:
        if self.stopped.is_set():
            return
        self.stopped.set()
        self.tasks.stopping = True
        self._deadline = asyncio.get_running_loop().time() + self.grace_seconds
        if self.started:
            self.tasks.start(self._pause())
        for source in self.sources:
            source.stop()
        self.router.stop()
        self.dispatcher.stop()
        self._diagnostics.mark(
            "admission_closed", reason="fatal" if self.error is not None else "shutdown",
        )
        self._dispatch_close = asyncio.create_task(self.dispatcher.aclose())
        if self.monitor is not None:
            self.monitor.cancel()
        self._closing = asyncio.create_task(self._close())

    async def _pause(self) -> None:
        self.scheduler.pause()

    async def aclose(self) -> asyncio.CancelledError | None:
        self.stop()
        assert self._closing is not None
        cancellation = await collect(self._closing, on_cancel=self.stop)
        self._closing.result()
        return cancellation

    async def _finish(self, operation: Coroutine[None, None, None]) -> None:
        task = asyncio.create_task(operation)
        await asyncio.gather(task, return_exceptions=True)
        if not task.cancelled():
            error = task.exception()
            if error is not None and self.error is None:
                self.error = error

    async def _close(self) -> None:
        operations = self.tasks.pending.copy()
        pending: set[asyncio.Future[None]] = operations | self.tasks.callbacks
        if pending:
            _, unfinished = await wait(
                pending, timeout=max(0, self._deadline - asyncio.get_running_loop().time()),
            )
            if unfinished:
                self._diagnostics.mark("grace_expired", reason="timeout")
            requested = False
            for task in operations:
                if task in unfinished and not task.cancelling():
                    task.cancel()
                    requested = True
            if requested:
                self._diagnostics.mark("cancel_requested", reason="timeout")
            await asyncio.gather(*pending, return_exceptions=True)
        assert self._dispatch_close is not None
        await asyncio.gather(self._dispatch_close, return_exceptions=True)
        if not self._dispatch_close.cancelled():
            error = self._dispatch_close.exception()
            if error is not None and self.error is None:
                self.error = error
        await self._finish(self.router.aclose())
        await self._finish(self.scheduler.aclose())
        if self._diagnostics.observer.enabled:
            self._diagnostics.mark(
                "drained", outcome="succeeded" if self.error is None else "failed",
                reason="fatal" if self.error is not None else None,
                since=self._deadline - self.grace_seconds,
            )
