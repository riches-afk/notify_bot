from collections.abc import Callable
from typing import Literal

from relay_engine.application.diagnostics import NullDiagnostics
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.domain.diagnostics import (
    DiagnosticMeasurements,
    DiagnosticOutcome,
    DiagnosticReason,
    LifecycleDetail,
)

type LifecycleStage = Literal[
    "beginning", "configuration", "preflight", "session", "running", "stopping",
    "admission_closed", "grace_expired", "cancel_requested", "cleanup", "drained",
]


class LifecycleDiagnostics:
    def __init__(
        self, observer: DiagnosticObserver | None, *, clock: Callable[[], float],
    ) -> None:
        self.observer = NullDiagnostics() if observer is None else observer
        self.clock = clock

    def begin(
        self, stage: LifecycleStage, *, reason: DiagnosticReason | None = None,
    ) -> float | None:
        if not self.observer.enabled:
            return None
        started = self.clock()
        self.mark(stage, outcome="started", reason=reason)
        return started

    def mark(
        self, stage: LifecycleStage, *, outcome: DiagnosticOutcome = "succeeded",
        reason: DiagnosticReason | None = None, since: float | None = None,
    ) -> None:
        if self.observer.enabled:
            duration = None if since is None else max(0, int((self.clock() - since) * 1000))
            self.observer.emit(LifecycleDetail(
                stage, outcome, reason, DiagnosticMeasurements(duration_ms=duration),
            ))
