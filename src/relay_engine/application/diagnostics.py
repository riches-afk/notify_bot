from collections import deque
from collections.abc import Callable
from typing import Final

from relay_engine.domain.diagnostics import (
    MAX_DIAGNOSTIC_COUNT,
    DiagnosticCorrelation,
    DiagnosticRecord,
    PhaseDetail,
    safe_correlation,
    safe_detail,
    validate_identifier,
)
from relay_engine.domain.errors import ValueConstraintError

DIAGNOSTIC_CAPACITY: Final = 1024


class NullDiagnostics:
    enabled: Final = False
    dropped: Final = 0

    def emit(
        self, detail: PhaseDetail, *, correlation: DiagnosticCorrelation | None = None,
    ) -> None:
        return

    def drain_records(self) -> tuple[DiagnosticRecord, ...]:
        return ()


class BufferedDiagnostics:
    """Mutable event-loop-local lossy DEBUG buffer, independent of outcome queues/counters.

    Use `if diagnostics.enabled: diagnostics.emit(PhaseDetail(...), correlation=...)`.
    Measure durations with the caller's monotonic clock, never from wall-clock differences.
    Only configured/engine-owned IDs belong in correlation. IDs exceeding 64 safe ASCII
    characters and unsupported values are dropped, not truncated, formatted or dumped.
    """

    enabled: Final = True

    def __init__(self, run_id: str, *, clock: Callable[[], int]) -> None:
        validate_identifier(run_id)
        self._run_id = run_id
        self._clock = clock
        self._records: deque[DiagnosticRecord] = deque(maxlen=DIAGNOSTIC_CAPACITY)
        self._dropped = 0

    @property
    def dropped(self) -> int:
        return self._dropped

    def emit(
        self, detail: PhaseDetail, *, correlation: DiagnosticCorrelation | None = None,
    ) -> None:
        try:
            checked_detail = safe_detail(detail)
            checked_correlation = (DiagnosticCorrelation() if correlation is None
                                   else safe_correlation(correlation))
            record = DiagnosticRecord(
                self._run_id, self._clock(), checked_detail, checked_correlation,
            )
        except ValueConstraintError:
            self._drop()
            return
        if len(self._records) == DIAGNOSTIC_CAPACITY:
            self._drop()
        self._records.append(record)

    def _drop(self) -> None:
        self._dropped = min(MAX_DIAGNOSTIC_COUNT, self._dropped + 1)

    def drain_records(self) -> tuple[DiagnosticRecord, ...]:
        records = tuple(self._records)
        self._records.clear()
        return records
