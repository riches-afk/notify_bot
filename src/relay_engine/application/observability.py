from collections import deque
from collections.abc import Callable
from typing import Final, assert_never

from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.delivery_errors import DELIVERY_ERROR_SUMMARIES
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import (
    OperationCount,
    RepositoryOperation,
    RepositoryOutcome,
    SourceStatus,
    TelemetrySample,
)

type _Record = PollingReport | StreamReport | RepositoryOutcome

_OPERATIONS: Final[tuple[RepositoryOperation, ...]] = (
    "commit_batch", "complete_routing", "fail_routing", "finish_success", "finish_failure",
    "reject_delivery", "release_unstarted", "recover_expired_claims",
)
_REPORT_CODES: Final = (
    "poll_ok", "poll_failed", "fetch_timeout", "backlog_soft", "backlog_hard",
    "backlog_resumed", "scheduler_failed", "stream_ok", "stream_failed", "stream_ended",
    "frame_rejected", "reconnect_scheduled", "gap_risk", "parent_parse_fallback",
    "summary_shortening_fallback",
)
_REASONS: Final = (
    "request", "response", "decode", "mapping", "checkpoint", "limit",
    "disconnect", "backpressure", "shutdown",
)
_ERROR_CODES: Final = tuple(sorted(set(DELIVERY_ERROR_SUMMARIES) | {
    "processor_input_kind", "template_missing_field", "processor_failed", "plugin_missing",
    "plugin_incompatible", "snapshot_missing", "snapshot_incompatible",
}))


def _source_key(metric: str, source_id: str | None, code: str | None = None) -> str:
    labels = f'source_id="{source_id if source_id is not None else ""}"'
    if code is not None:
        labels += f',code="{code}"'
    return f"relay_{metric}_total{{{labels}}}"


class InMemoryTelemetry:
    """Mutable process-local counters and a lossy, bounded correlation-log buffer, never a queue."""

    def __init__(self, source_ids: tuple[str, ...], *, clock: Callable[[], int]) -> None:
        if len(set(source_ids)) != len(source_ids):
            raise ValueConstraintError("telemetry source inventory must be unique")
        self._sources = {source_id: SourceStatus(source_id, None) for source_id in source_ids}
        self._clock = clock
        self._operations = {operation: OperationCount(operation, 0, 0) for operation in _OPERATIONS}
        self._records: deque[_Record] = deque(maxlen=1024)
        self._metrics = {"relay_observation_records_dropped_total": 0}
        for source_id in (*source_ids, None):
            for code in _REPORT_CODES:
                self._metrics[_source_key("source_reports", source_id, code)] = 0
            for reason in _REASONS:
                self._metrics[_source_key("source_reasons", source_id, reason)] = 0
            for metric in ("inserted_events", "duplicate_events"):
                self._metrics[_source_key(metric, source_id)] = 0
        for code in _ERROR_CODES:
            self._metrics[f'relay_repository_errors_total{{code="{code}"}}'] = 0

    def emit(self, report: _Record) -> None:
        source_id = report.source_id
        if source_id is not None and source_id not in self._sources:
            raise ValueConstraintError("telemetry source is not in the configured inventory")
        match report:
            case RepositoryOutcome():
                count = self._operations[report.operation]
                self._operations[report.operation] = OperationCount(
                    report.operation, count.calls + 1, count.affected + report.affected,
                )
                if report.offered is not None:
                    self._metrics[_source_key("inserted_events", source_id)] += report.affected
                    self._metrics[_source_key("duplicate_events", source_id)] += (
                        report.offered - report.affected
                    )
                if report.error_code is not None:
                    self._metrics[
                        f'relay_repository_errors_total{{code="{report.error_code}"}}'
                    ] += 1
            case PollingReport() | StreamReport():
                self._report(report)
            case unreachable:
                assert_never(unreachable)
        if len(self._records) == self._records.maxlen:
            self._metrics["relay_observation_records_dropped_total"] += 1
        self._records.append(report)

    def _report(self, report: PollingReport | StreamReport) -> None:
        source_id = report.source_id
        self._metrics[_source_key("source_reports", source_id, report.code)] += 1
        if report.reason is not None:
            self._metrics[_source_key("source_reasons", source_id, report.reason)] += 1
        match report.code:
            case "poll_ok" | "stream_ok":
                if source_id is not None:
                    self._sources[source_id] = SourceStatus(source_id, self._clock())
            case ("poll_failed" | "fetch_timeout" | "backlog_soft" | "backlog_hard"
                  | "backlog_resumed" | "scheduler_failed" | "stream_failed" | "stream_ended"
                  | "frame_rejected" | "reconnect_scheduled" | "gap_risk"
                  | "parent_parse_fallback" | "summary_shortening_fallback"):
                return
            case unreachable:
                assert_never(unreachable)

    def sample(self, now_ms: int) -> TelemetrySample:
        return TelemetrySample(
            now_ms, tuple(self._operations.values()), tuple(self._sources.values()),
        )

    def metric_counts(self) -> tuple[tuple[str, int], ...]:
        """Return fixed aggregate counts without I/O, labels or database/remote-state inference.

        Source fetch errors count observed poll_failed, fetch_timeout, stream_failed and
        stream_ended reports, not measured remote data loss. All counters are process-local.
        """
        operations = tuple(
            (f"repository_{count.operation}_{name}_total", value)
            for count in self._operations.values()
            for name, value in (("calls", count.calls), ("affected", count.affected))
        )
        source_ids = (*self._sources, None)
        reports = {
            code: sum(self._metrics[_source_key("source_reports", source_id, code)]
                      for source_id in source_ids)
            for code in _REPORT_CODES
        }
        return (
            *operations,
            ("source_fetch_success_total", reports["poll_ok"] + reports["stream_ok"]),
            ("source_fetch_errors_total", reports["poll_failed"] + reports["fetch_timeout"]
             + reports["stream_failed"] + reports["stream_ended"]),
            ("ws_reconnect_total", reports["reconnect_scheduled"]),
            ("ws_gap_risk_total", reports["gap_risk"]),
            ("inbound_inserted_total", sum(
                self._metrics[_source_key("inserted_events", source_id)] for source_id in source_ids
            )),
            ("inbound_duplicate_total", sum(
                self._metrics[_source_key("duplicate_events", source_id)]
                for source_id in source_ids
            )),
            ("route_success_total", self._operations["complete_routing"].calls),
            ("route_error_total", self._operations["fail_routing"].calls),
            ("delivery_success_total", self._operations["finish_success"].affected),
            ("delivery_unknown_total", sum(
                self._metrics[f'relay_repository_errors_total{{code="{code}"}}']
                for code in ("send_unknown", "send_timeout")
            )),
            ("observation_records_dropped_total",
             self._metrics["relay_observation_records_dropped_total"]),
        )

    def drain_records(self) -> tuple[PollingReport | StreamReport | RepositoryOutcome, ...]:
        """Transfer safe log records to the caller; dropped-record totals survive draining."""
        records = tuple(self._records)
        self._records.clear()
        return records
