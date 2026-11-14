from typing import Protocol

from relay_engine.domain.diagnostics import DiagnosticCorrelation, PhaseDetail


class DiagnosticObserver(Protocol):
    """Optional synchronous, no-I/O observations; application emits pure processing trace values.

    Check enabled before reading clocks, constructing details/correlation, or collecting traces.
    emit captures occurrence time and the Runtime run ID, independently of batch flush time.
    Stage callers use domain.diagnostics.bounded_identifier on configured/engine IDs before
    constructing correlation, omitting oversized/unsupported IDs. Never use external IDs.
    """

    @property
    def enabled(self) -> bool: ...

    def emit(
        self, detail: PhaseDetail, *, correlation: DiagnosticCorrelation | None = None,
    ) -> None: ...
