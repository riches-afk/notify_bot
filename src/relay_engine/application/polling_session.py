import asyncio
import sys
from collections.abc import Callable

from relay_engine.application.client_runtime import ClientRuntime
from relay_engine.application.delivery_dispatcher import DeliveryDispatcher
from relay_engine.application.polling_lifecycle import PollingLifecycle
from relay_engine.application.polling_tasks import PollingTasks, collect
from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.application.routing_worker import RoutingWorker
from relay_engine.application.source_runner import SourceRunner
from relay_engine.application.source_runtime import OwnedPollingSource
from relay_engine.application.ws_supervisor import WebSocketSupervisor
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.polling import PollingReport, PollingReporter, PollingStorage
from relay_engine.contracts.scheduler import PollingScheduler
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polling import SchedulerError
from relay_engine.domain.runtime_status import SessionObservation
from relay_engine.infrastructure.config_schema import RelayConfig


class PollingSession:
    def __init__(
        self, storage: PollingStorage, runtime: ClientRuntime, *, compiler: RoutingCompiler,
        sources: tuple[OwnedPollingSource, ...], scheduler: PollingScheduler,
        config: RelayConfig, reporter: PollingReporter, clock: Callable[[], int],
        supervisors: tuple[WebSocketSupervisor, ...] = (),
        diagnostics: DiagnosticObserver | None = None,
    ) -> None:
        self.repository = storage.inbox
        self.deliveries = storage.deliveries
        self._clock = clock
        self._reporter = reporter
        self._scan_interval = config.workers.routing_scan_interval_seconds
        self._router = RoutingWorker(storage.inbox, compiler, clock=clock, diagnostics=diagnostics)
        self._dispatcher = DeliveryDispatcher(
            storage.deliveries, runtime, clock=clock, diagnostics=diagnostics,
        )
        self._sources = tuple(SourceRunner(
            owned.source, storage.inbox, owned.binding,
            backlog_soft_limit=config.workers.backlog_soft_limit,
            backlog_hard_limit=config.workers.backlog_hard_limit,
            on_committed=self._router.notify, reporter=reporter, diagnostics=diagnostics,
            acquire=owned.acquire,
        ) for owned in sources)
        self._supervisors = supervisors
        self._tasks = PollingTasks(self._fail)
        self._lifecycle = PollingLifecycle(
            self._tasks, scheduler, router=self._router, dispatcher=self._dispatcher,
            sources=(*self._sources, *supervisors),
            grace_seconds=config.engine.shutdown_grace_seconds,
            diagnostics=diagnostics,
        )
        self._owner: asyncio.Task[None] | None = None
        self._invoked = False
        self._finished = asyncio.Event()
        self._finished.set()

    @property
    def observation(self) -> SessionObservation:
        """Read owned lifecycle and physical drain completion without starting work."""
        lifecycle = self._lifecycle
        closing = lifecycle._closing
        drained = closing is not None and closing.done() and self._finished.is_set()
        if lifecycle.error is not None:
            return SessionObservation("failed", lifecycle.error, drained)
        if drained:
            return SessionObservation("stopped", None, True)
        if lifecycle.stopped.is_set():
            return SessionObservation("stopping", None, False)
        if self._invoked and lifecycle.started:
            return SessionObservation("running", None, False)
        return SessionObservation("starting", None, False)

    async def run(self) -> None:
        """Run once explicitly; stop and physically drain before returning or raising."""
        if self._invoked or self._lifecycle.stopped.is_set():
            raise ValueConstraintError("polling session cannot overlap or restart")
        self._invoked = True
        self._owner = asyncio.current_task()
        self._finished.clear()
        cancellation = None
        completed = False
        try:
            recovery = self._tasks.start(self._recover())
            cancellation = await collect(recovery, on_cancel=self.stop)
            if not self._lifecycle.stopped.is_set():
                self._tasks.start(self._router.run(wait=self._after_routing), worker=True)
                self._tasks.start(self._dispatcher.run(), worker=True)
                self._lifecycle.monitor = self._tasks.start(self._monitor(), worker=True)
                self._lifecycle.scheduler.start()
                self._lifecycle.started = True
                for supervisor in self._supervisors:
                    self._tasks.start(self._stream(supervisor), worker=True)
                await self._lifecycle.stopped.wait()
            completed = True
        except asyncio.CancelledError as interrupted:
            cancellation = interrupted
            completed = True
        finally:
            failure = None if completed else sys.exception()
            if failure is not None and not isinstance(failure, asyncio.CancelledError):
                self._lifecycle.fail(failure)
            try:
                closing_cancellation = await self._lifecycle.aclose()
                if cancellation is None:
                    cancellation = closing_cancellation
            finally:
                self._owner = None
                self._finished.set()
        if self._lifecycle.error is not None:
            raise self._lifecycle.error
        if cancellation is not None:
            raise cancellation

    def stop(self) -> None:
        self._lifecycle.stop()

    async def aclose(self) -> None:
        """Share the first shutdown budget; physical drain can exceed its grace interval."""
        cancellation = await self._lifecycle.aclose()
        if self._owner is not None and self._owner is not asyncio.current_task():
            finished = asyncio.create_task(self._finished.wait())
            interrupted = await collect(finished, on_cancel=self.stop)
            if cancellation is None:
                cancellation = interrupted
        if self._lifecycle.error is not None:
            raise self._lifecycle.error
        if cancellation is not None:
            raise cancellation

    def _fail(self, error: BaseException) -> None:
        self._lifecycle.fail(error)

    async def _recover(self) -> None:
        await self.deliveries.recover_expired_claims(self._clock())

    async def _stream(self, supervisor: WebSocketSupervisor) -> None:
        if not self._lifecycle.stopped.is_set():
            await supervisor.run()

    async def _monitor(self) -> None:
        try:
            await self._lifecycle.scheduler.wait_failure()
        except SchedulerError:
            self._reporter.emit(PollingReport(None, "scheduler_failed"))
            raise

    async def _after_routing(self, wake: asyncio.Event) -> None:
        self._dispatcher.notify()
        deadline = asyncio.timeout(self._scan_interval)
        try:
            async with deadline:
                await wake.wait()
        except TimeoutError:
            if not deadline.expired():
                raise

    async def _poll(self, index: int) -> None:
        if self._lifecycle.stopped.is_set():
            return
        callback: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._tasks.callbacks.add(callback)
        try:
            operation = self._tasks.start(self._sources[index].run_once())
            cancellation = await collect(operation, on_cancel=self.stop)
            if cancellation is not None:
                raise cancellation
        finally:
            callback.set_result(None)
            self._tasks.callbacks.discard(callback)
