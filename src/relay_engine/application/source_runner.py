import asyncio
import time
from collections.abc import Callable, Coroutine
from typing import assert_never

from relay_engine.application.acquired_work import Acquire, AcquiredWork, DeferredWork
from relay_engine.application.acquisition_diagnostics import AcquisitionDiagnostics
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.polling import PollingReport, PollingReporter, PollingRepository
from relay_engine.contracts.source import PollingSource
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.polling import PollBinding, SourceError, SourceFinalizationError
from relay_engine.domain.repository import BatchCommit


async def _cancellable[Result](operation: Coroutine[None, None, Result]) -> Result:
    task = asyncio.create_task(operation)
    collector = asyncio.gather(task, return_exceptions=True)
    try:
        await asyncio.shield(collector)
    except asyncio.CancelledError:
        task.cancel()
        while not collector.done():
            try:
                await asyncio.shield(collector)
            except asyncio.CancelledError:
                continue
        raise
    return task.result()


class SourceRunner:
    def __init__(
        self, source: PollingSource, repository: PollingRepository[DedupPolicy],
        binding: PollBinding, *, backlog_soft_limit: int, backlog_hard_limit: int,
        on_committed: Callable[[], None], reporter: PollingReporter,
        acquire: Acquire | None = None,
        diagnostics: DiagnosticObserver | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source
        self._acquire = acquire
        self._repository = repository
        self._binding = binding
        self._backlog_soft_limit = backlog_soft_limit
        self._backlog_hard_limit = backlog_hard_limit
        self._on_committed = on_committed
        self._reporter = reporter
        self._diagnostics = AcquisitionDiagnostics(diagnostics, binding.source_id, monotonic)
        self._active = False
        self._stopped = False
        self._paused = False

    async def run_once(self) -> None:
        if self._stopped or self._active:
            return
        self._active = True
        try:
            await self._poll()
        finally:
            self._active = False

    def stop(self) -> None:
        self._stopped = True

    async def _poll(self) -> None:
        source_id = self._binding.source_id
        backlog = await _cancellable(self._repository.count_backlog())
        if backlog >= self._backlog_hard_limit:
            self._paused = True
            self._diagnostics.backpressure(backlog, paused=True)
            self._reporter.emit(PollingReport(source_id, "backlog_hard", backlog=backlog))
            return
        if backlog >= self._backlog_soft_limit:
            self._paused = True
            self._diagnostics.backpressure(backlog, paused=True)
            self._reporter.emit(PollingReport(source_id, "backlog_soft", backlog=backlog))
            return
        if self._paused:
            self._paused = False
            self._diagnostics.backpressure(backlog, paused=False)
            self._reporter.emit(PollingReport(source_id, "backlog_resumed", backlog=backlog))
        checkpoint = await _cancellable(self._repository.get_checkpoint(source_id))
        deadline = asyncio.timeout(self._binding.timeout_seconds)
        work: AcquiredWork | DeferredWork
        try:
            with self._diagnostics.acquiring("fetch", deadline=deadline) as observation:
                async with deadline:
                    if self._acquire is None:
                        work = AcquiredWork(await _cancellable(self._source.fetch(checkpoint)))
                    else:
                        work = await _cancellable(self._acquire(checkpoint))
                if observation is not None:
                    match work:
                        case AcquiredWork():
                            observation.result = len(work.original_batch.events)
                        case DeferredWork():
                            observation.result = work.observed_event_count
                        case unreachable:
                            assert_never(unreachable)
        except TimeoutError:
            if not deadline.expired():
                raise
            self._reporter.emit(PollingReport(source_id, "fetch_timeout"))
            return
        except SourceError as error:
            self._reporter.emit(PollingReport(source_id, "poll_failed", reason=error.code))
            return
        match work:
            case AcquiredWork():
                batch = work.original_batch
                if work.complete is not None:
                    batch = await _cancellable(work.complete())
            case DeferredWork():
                try:
                    batch = await _cancellable(work.complete())
                except SourceFinalizationError as error:
                    self._reporter.emit(PollingReport(source_id, "poll_failed", reason=error.code))
                    return
            case unreachable:
                assert_never(unreachable)
        commit = BatchCommit(
            source_id, batch, self._binding.config_hash, self._binding.dedup_policy,
        )
        try:
            with self._diagnostics.committing(commit) as committed:
                inserted = await _cancellable(self._repository.commit_batch(commit))
                if committed is not None:
                    committed.result = inserted
        except ValueConstraintError:
            self._reporter.emit(PollingReport(source_id, "poll_failed", reason="mapping"))
            return
        self._on_committed()
        self._reporter.emit(PollingReport(source_id, "poll_ok"))
