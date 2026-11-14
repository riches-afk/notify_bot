import asyncio
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Literal, assert_never

from relay_engine.application.diagnostics import NullDiagnostics
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.domain.diagnostics import (
    AcquisitionDetail,
    DiagnosticCorrelation,
    DiagnosticMeasurements,
    DiagnosticOutcome,
    DiagnosticReason,
    IngestDetail,
    bounded_identifier,
)
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy, StorageError
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.polling import SourceError, SourceErrorCode
from relay_engine.domain.repository import BatchCommit


class Observation[Result]:
    def __init__(self, result: Result) -> None:
        self.result = result


def _failure(
    error: BaseException, *, commit: bool = False, deadline: asyncio.Timeout | None = None,
) -> tuple[DiagnosticOutcome, DiagnosticReason]:
    match error:
        case asyncio.CancelledError():
            return ("unknown" if commit else "cancelled"), "shutdown"
        case SourceError(code=code):
            return "failed", code
        case ValueConstraintError() if commit:
            return "failed", "mapping"
        case StorageError():
            return "unknown", "storage"
        case TimeoutError() if deadline is not None and deadline.expired():
            return "failed", "timeout"
        case StopAsyncIteration():
            return "skipped", "disconnect"
        case BaseException():
            return ("unknown" if commit else "failed"), "fatal"
        case unreachable:
            assert_never(unreachable)


class AcquisitionDiagnostics:
    def __init__(
        self, observer: DiagnosticObserver | None, source_id: str,
        monotonic: Callable[[], float],
    ) -> None:
        self._observer = NullDiagnostics() if observer is None else observer
        self._source_id = source_id
        self._monotonic = monotonic

    def _emit(self, detail: AcquisitionDetail | IngestDetail) -> None:
        self._observer.emit(detail, correlation=DiagnosticCorrelation(
            source_id=bounded_identifier(self._source_id),
        ))

    def connection(
        self, outcome: Literal["started", "failed"], reason: SourceErrorCode | None = None,
    ) -> None:
        if self._observer.enabled:
            self._emit(AcquisitionDetail("connect", outcome, reason))

    def reconnect(self) -> None:
        if self._observer.enabled:
            self._emit(AcquisitionDetail("reconnect", "started", "retry"))

    def backpressure(self, backlog: int, *, paused: bool) -> None:
        if self._observer.enabled:
            self._emit(AcquisitionDetail(
                "backpressure", "skipped" if paused else "succeeded",
                "backpressure" if paused else None, DiagnosticMeasurements(item_count=backlog),
            ))

    @contextmanager
    def acquiring(
        self, stage: Literal["fetch", "frame"], *, deadline: asyncio.Timeout | None = None,
    ) -> Iterator[Observation[SourceBatch | None] | None]:
        if not self._observer.enabled:
            yield None
            return
        started = self._monotonic()
        self._emit(AcquisitionDetail(stage, "started"))
        observation = Observation[SourceBatch | None](None)
        completed = False
        try:
            yield observation
            completed = True
        finally:
            error = None if completed else sys.exception()
            elapsed = int((self._monotonic() - started) * 1000)
            if error is not None:
                outcome, reason = _failure(error, deadline=deadline)
                self._emit(AcquisitionDetail(stage, outcome, reason,
                                            DiagnosticMeasurements(duration_ms=elapsed)))
            elif observation.result is None:
                self._emit(AcquisitionDetail(stage, "cancelled", "shutdown",
                                            DiagnosticMeasurements(duration_ms=elapsed)))
            else:
                count = len(observation.result.events)
                self._emit(AcquisitionDetail(
                    stage, "succeeded", "empty" if count == 0 else None,
                    DiagnosticMeasurements(duration_ms=elapsed, item_count=count),
                ))

    @contextmanager
    def committing(
        self, commit: BatchCommit[DedupPolicy],
    ) -> Iterator[Observation[int] | None]:
        if not self._observer.enabled:
            yield None
            return
        offered = len(commit.batch.events)
        checkpoint: DiagnosticReason | None = "checkpoint" if commit.batch.has_checkpoint else None
        self._emit(IngestDetail("admit", "succeeded", checkpoint,
                                DiagnosticMeasurements(item_count=offered)))
        started = self._monotonic()
        self._emit(IngestDetail("commit", "started", checkpoint,
                                DiagnosticMeasurements(item_count=offered)))
        observation = Observation(0)
        completed = False
        try:
            yield observation
            completed = True
        finally:
            error = None if completed else sys.exception()
            elapsed = int((self._monotonic() - started) * 1000)
            if error is not None:
                outcome, reason = _failure(error, commit=True)
                self._emit(IngestDetail("commit", outcome, reason,
                                       DiagnosticMeasurements(duration_ms=elapsed)))
            else:
                inserted = observation.result
                self._emit(IngestDetail("commit", "succeeded", measurements=DiagnosticMeasurements(
                    duration_ms=elapsed, item_count=inserted,
                )))
                if offered > inserted:
                    self._emit(IngestDetail("commit", "skipped", "duplicate",
                                           DiagnosticMeasurements(item_count=offered - inserted)))
