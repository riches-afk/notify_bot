import asyncio
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Literal, assert_never

from relay_engine.application.acquisition_diagnostics import AcquisitionDiagnostics
from relay_engine.application.polling_tasks import collect
from relay_engine.application.source_runner import _cancellable
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.polling import PollingRepository
from relay_engine.contracts.source import StreamingSource
from relay_engine.contracts.streaming import ClosableSourceIterator, StreamReport, StreamReporter
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.polling import SourceError
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.streaming import StreamBinding


class WebSocketSupervisor:
    def __init__(
        self, source: StreamingSource, repository: PollingRepository[DedupPolicy],
        binding: StreamBinding, *, backlog_soft_limit: int, backlog_hard_limit: int,
        pressure_interval_seconds: float = 1, on_committed: Callable[[], None],
        reporter: StreamReporter, jitter: Callable[[], float],
        wait: Callable[[float, asyncio.Event], Awaitable[None]] | None = None,
        diagnostics: DiagnosticObserver | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source
        self._repository = repository
        self._binding = binding
        self._soft = backlog_soft_limit
        self._hard = backlog_hard_limit
        self._pressure_interval = pressure_interval_seconds
        self._on_committed = on_committed
        self._reporter = reporter
        self._jitter = jitter
        self._wait = wait
        self._diagnostics = AcquisitionDiagnostics(diagnostics, binding.source_id, monotonic)
        self._stopped = asyncio.Event()
        self._invoked = False
        self._advance: asyncio.Task[SourceBatch] | None = None
        self._advance_cancelled = False
        self._pressure: Literal["backlog_soft", "backlog_hard"] | None = None
        self._base = 1.0
        match binding.policy.replay:
            case "none":
                self._replay = False
            case "checkpoint":
                self._replay = True
            case unreachable:
                assert_never(unreachable)

    async def run(self) -> None:
        if self._invoked or self._stopped.is_set():
            raise ValueConstraintError("stream supervisor cannot overlap or restart")
        self._invoked = True
        while not self._stopped.is_set():
            if await self._pressured():
                await self._delay(self._pressure_interval)
                continue
            if self._stopped.is_set():
                return
            report = await self._attempt()
            if report is None:
                continue
            self._reporter.emit(report)
            self._gap("disconnect")
            if self._stopped.is_set():
                return
            cap = self._binding.policy.reconnect_max_seconds
            delay = min(cap, self._base * self._jitter())
            self._base = min(cap, self._base * 2)
            self._reporter.emit(StreamReport(
                self._binding.source_id, "reconnect_scheduled", delay_seconds=delay,
            ))
            self._diagnostics.reconnect()
            await self._delay(delay)

    def stop(self) -> None:
        self._stopped.set()
        if (self._advance is not None and not self._advance.done()
                and not self._advance_cancelled):
            self._advance_cancelled = True
            self._advance.cancel()

    async def _delay(self, seconds: float) -> None:
        if self._wait is not None:
            await self._wait(seconds, self._stopped)
            return
        deadline = asyncio.timeout(seconds)
        try:
            async with deadline:
                await self._stopped.wait()
        except TimeoutError:
            if not deadline.expired():
                raise

    def _gap(self, reason: Literal["disconnect", "backpressure", "shutdown"]) -> None:
        if not self._replay:
            self._reporter.emit(StreamReport(self._binding.source_id, "gap_risk", reason))

    async def _pressured(self) -> bool:
        backlog = await _cancellable(self._repository.count_backlog())
        level: Literal["backlog_soft", "backlog_hard"] | None = None
        if backlog >= self._hard:
            level = "backlog_hard"
        elif backlog >= self._soft:
            level = "backlog_soft"
        if level is not None:
            if level != self._pressure:
                self._diagnostics.backpressure(backlog, paused=True)
                self._reporter.emit(StreamReport(self._binding.source_id, level, backlog=backlog))
                if self._pressure is None:
                    self._gap("backpressure")
            self._pressure = level
            return True
        if self._pressure is not None:
            self._diagnostics.backpressure(backlog, paused=False)
            self._reporter.emit(StreamReport(
                self._binding.source_id, "backlog_resumed", backlog=backlog,
            ))
            self._pressure = None
        return False

    async def _attempt(self) -> StreamReport | None:
        checkpoint = await _cancellable(self._repository.get_checkpoint(self._binding.source_id))
        if self._stopped.is_set():
            return None
        self._diagnostics.connection("started")
        try:
            iterator = self._source.stream(checkpoint)
        except SourceError as error:
            self._diagnostics.connection("failed", error.code)
            return StreamReport(self._binding.source_id, "stream_failed", error.code)
        if not isinstance(iterator, ClosableSourceIterator):
            raise ConfigurationError(
                "sources.streaming", "stream iterator must support explicit close",
            )
        completed = False
        try:
            report = await self._consume(iterator)
            completed = True
        finally:
            primary = None if completed else sys.exception()
            if isinstance(primary, asyncio.CancelledError):
                self.stop()
            closing = asyncio.create_task(self._close(iterator))
            cancellation = await collect(closing, on_cancel=self.stop)
            if primary is not None:
                raise primary
            if cancellation is not None:
                raise cancellation
            close_error = closing.result()
        if close_error is not None:
            return StreamReport(self._binding.source_id, "stream_failed", close_error.code)
        return report

    async def _close(self, iterator: ClosableSourceIterator) -> SourceError | None:
        error = None
        try:
            await iterator.aclose()
        except SourceError as failure:
            error = failure
        if self._stopped.is_set():
            self._gap("shutdown")
        return error

    async def _next(self, iterator: ClosableSourceIterator) -> SourceBatch | None:
        if self._stopped.is_set():
            return None
        self._advance_cancelled = False
        task = asyncio.create_task(iterator.__anext__())
        self._advance = task
        try:
            cancellation = await collect(task, on_cancel=self.stop)
        finally:
            self._advance = None
        if cancellation is not None:
            raise cancellation
        if task.cancelled() and self._stopped.is_set():
            return None
        batch = task.result()
        return None if self._advance_cancelled else batch

    async def _consume(self, iterator: ClosableSourceIterator) -> StreamReport | None:
        while not self._stopped.is_set():
            if await self._pressured():
                return None
            try:
                with self._diagnostics.acquiring("frame") as observation:
                    batch = await self._next(iterator)
                    if observation is not None:
                        observation.result = None if batch is None else len(batch.events)
            except StopAsyncIteration:
                return StreamReport(self._binding.source_id, "stream_ended")
            except SourceError as error:
                return StreamReport(self._binding.source_id, "stream_failed", error.code)
            if batch is None:
                return None
            if batch.has_checkpoint and not self._replay:
                raise ConfigurationError(
                    "sources.streaming", "nonreplay stream cannot supply a checkpoint",
                )
            commit = BatchCommit(
                self._binding.source_id, batch,
                self._binding.config_hash, self._binding.dedup_policy,
            )
            try:
                with self._diagnostics.committing(commit) as committed:
                    inserted = await _cancellable(self._repository.commit_batch(commit))
                    if committed is not None:
                        committed.result = inserted
            except ValueConstraintError:
                return StreamReport(self._binding.source_id, "stream_failed", "mapping")
            self._base = 1.0
            self._on_committed()
            self._reporter.emit(StreamReport(self._binding.source_id, "stream_ok"))
        return None
