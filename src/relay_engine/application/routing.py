from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final

from relay_engine.application.processor_registry import processor_registry
from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.application.routing_worker import RoutingWorker, _now_ms
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.repository import InboxRepository
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings, _drain
from relay_engine.infrastructure.sqlite_routing import _jitter, open_routing_inbox

_DEFAULT_RETRY_POLICY: Final = RoutingRetryPolicy()


@dataclass(frozen=True, slots=True)
class RoutingSession:
    repository: InboxRepository[DedupPolicy]
    worker: RoutingWorker


@asynccontextmanager
async def open_routing(
    settings: SqliteSettings, *, retry_policy: RoutingRetryPolicy = _DEFAULT_RETRY_POLICY,
    registry: Registry | None = None, clock: Callable[[], int] = _now_ms,
    jitter: Callable[[], float] = _jitter, diagnostics: DiagnosticObserver | None = None,
) -> AsyncIterator[RoutingSession]:
    """Own storage without starting tasks; explicitly await run_once or run on the worker.

    The caller owns any run task. Context exit stops and drains active routing before
    closing SQLite; stop finishes the current event without beginning another one.
    Clock and jitter are shared with storage so scans and retries use the same time base.
    """
    selected_registry = processor_registry() if registry is None else registry
    async with open_routing_inbox(
        settings, retry_policy=retry_policy, clock=clock, jitter=jitter,
    ) as repository:
        worker = RoutingWorker(
            repository, RoutingCompiler(selected_registry), clock=clock, diagnostics=diagnostics,
        )
        try:
            yield RoutingSession(repository, worker)
        finally:
            await _drain(worker.aclose())
