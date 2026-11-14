import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic, time_ns
from typing import assert_never

from relay_engine.application.diagnostics import NullDiagnostics
from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.application.routing_diagnostics import RoutingDiagnostics
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.repository import InboxRepository
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.processing_evaluation import RoutingFailed, RoutingReturned
from relay_engine.domain.processing_trace import MAX_TRACE_DECISIONS
from relay_engine.domain.routing_errors import RoutingError, RoutingFailure
from relay_engine.processing.router import PureRouter


def _now_ms() -> int:
    return time_ns() // 1_000_000


async def _wait_for_scan(wake: asyncio.Event) -> None:
    try:
        async with asyncio.timeout(1):
            await wake.wait()
    except TimeoutError:
        return


class RoutingWorker:
    def __init__(
        self, repository: InboxRepository[DedupPolicy], compiler: RoutingCompiler,
        *, clock: Callable[[], int] = _now_ms, diagnostics: DiagnosticObserver | None = None,
        monotonic: Callable[[], float] = monotonic,
    ) -> None:
        self._repository = repository
        self._compiler = compiler
        self._clock = clock
        self._diagnostics = NullDiagnostics() if diagnostics is None else diagnostics
        self._monotonic = monotonic
        self._router = PureRouter()
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._stopped = False
        self._running = False
        self._finished = asyncio.Event()
        self._finished.set()

    async def run_once(self, limit: int = 50) -> int:
        async with self._lock:
            if self._stopped:
                return 0
            events = await self._repository.list_due_events(self._clock(), limit)
            examined = 0
            for event in events:
                if self._stopped:
                    break
                examined += 1
                snapshot = await self._repository.read_snapshot_for_routing(event.route_config_hash)
                diagnostic = (RoutingDiagnostics(self._diagnostics, event)
                              if self._diagnostics.enabled else None)
                try:
                    if snapshot is None:
                        raise RoutingError("snapshot_missing")
                    compiled = self._compiler.compile(snapshot)
                except RoutingError as error:
                    if diagnostic is not None:
                        diagnostic.snapshot("failed")
                    failure = RoutingFailure(error.code)
                else:
                    if diagnostic is not None:
                        diagnostic.snapshot("succeeded")
                    try:
                        if diagnostic is None:
                            intents = await self._router.route(event, compiled)
                        else:
                            started = self._monotonic()
                            result = await self._router.evaluate(
                                event, compiled, trace_limit=MAX_TRACE_DECISIONS,
                            )
                            duration_ms = int((self._monotonic() - started) * 1000)
                            diagnostic.evaluated(result, duration_ms)
                            match result:
                                case RoutingReturned(intents=intents):
                                    pass
                                case RoutingFailed(error=evaluation_error):
                                    raise evaluation_error
                                case unreachable:
                                    assert_never(unreachable)
                    except RoutingError as error:
                        failure = RoutingFailure(error.code)
                    else:
                        await self._repository.complete_routing(event.id, intents)
                        if diagnostic is not None:
                            diagnostic.acknowledged(len(intents))
                        continue
                await self._repository.fail_routing(event.id, failure)
                if diagnostic is not None:
                    diagnostic.acknowledged()
            return examined

    async def run(
        self, *, wait: Callable[[asyncio.Event], Awaitable[None]] = _wait_for_scan,
    ) -> None:
        """Scan every second or on notify; injected waits must return when stop sets wake."""
        if self._running:
            raise ValueConstraintError("routing worker already has an active run loop")
        self._running = True
        self._finished.clear()
        try:
            while not self._stopped:
                self._wake.clear()
                await self.run_once()
                if not self._stopped:
                    await wait(self._wake)
        finally:
            self._running = False
            self._finished.set()

    def notify(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stopped = True
        self.notify()

    async def aclose(self) -> None:
        """Finish current work and the explicit run loop before the repository is closed."""
        self.stop()
        await self._finished.wait()
        async with self._lock:
            return
