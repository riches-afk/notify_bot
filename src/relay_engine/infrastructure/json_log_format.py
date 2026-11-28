import json
import logging
from typing import Final, Literal, NotRequired, TypedDict, assert_never

from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polymarket_shortening_errors import (
    SummaryShorteningFailureCode,
    SummaryShorteningField,
    SummaryShorteningLlmCode,
    SummaryShorteningStage,
    SummaryShorteningStopReason,
)
from relay_engine.domain.runtime_status import RepositoryOutcome, RuntimePhase

type LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
type Report = PollingReport | StreamReport | RepositoryOutcome

METRIC_NAMES: Final = frozenset({
    "source_fetch_success_total", "source_fetch_errors_total", "source_last_success_timestamp",
    "ws_reconnect_total", "ws_gap_risk_total", "inbound_inserted_total", "inbound_duplicate_total",
    "inbound_pending", "inbound_oldest_pending_seconds", "route_success_total", "route_error_total",
    "route_dead_total", "delivery_success_total", "delivery_retry_total", "delivery_dead_total",
    "delivery_unknown_total", "delivery_latency_seconds", "delivery_backlog",
    "logging_failures_total", "observation_records_dropped_total",
    "diagnostic_records_dropped_total",
} | {
    f"repository_{operation}_{measurement}_total"
    for operation in (
        "commit_batch", "complete_routing", "fail_routing", "finish_success", "finish_failure",
        "reject_delivery", "release_unstarted", "recover_expired_claims",
    )
    for measurement in ("calls", "affected")
})
_LEVEL_NAMES: Final = {
    logging.DEBUG: "DEBUG", logging.INFO: "INFO",
    logging.WARNING: "WARNING", logging.ERROR: "ERROR",
}


class _ShorteningFields(TypedDict):
    stage: SummaryShorteningStage
    failure_code: SummaryShorteningFailureCode
    field: SummaryShorteningField | None
    parent_slot: int | None
    child_slot: int | None
    duration_ms: int | None
    parent_count: int | None
    child_count: int | None
    input_bytes: int | None
    reply_bytes: int | None
    json_line: int | None
    json_column: int | None
    code: SummaryShorteningLlmCode | None
    status_code: int | None
    attempts: int | None
    retryable: bool | None
    stop_reason: SummaryShorteningStopReason | None
    last_error_code: SummaryShorteningLlmCode | None
    retry_after_seconds: float | None


class _Fields(TypedDict):
    timestamp_utc: str
    level: str
    component: str
    source_id: str | None
    event_id: str | None
    route_id: str | None
    target_id: str | None
    delivery_id: str | None
    attempt_no: int | None
    error_code: str | None
    duration_ms: int | None
    code: NotRequired[str]
    operation: NotRequired[str]
    affected: NotRequired[int]
    offered: NotRequired[int | None]
    duplicates: NotRequired[int | None]
    backlog: NotRequired[int]
    parent_ordinal: NotRequired[int]
    fallback: NotRequired[Literal[True]]
    detail: NotRequired[_ShorteningFields]
    delay_seconds: NotRequired[float]
    phase: NotRequired[RuntimePhase]
    counts: NotRequired[dict[str, int]]


def validate_metrics(metrics: tuple[tuple[str, int], ...]) -> None:
    if len(metrics) > len(METRIC_NAMES):
        raise ValueConstraintError("JSON log metrics exceed the fixed inventory")
    names: set[str] = set()
    for name, value in metrics:
        if name not in METRIC_NAMES or name in names or type(value) is not int or value < 0:
            raise ValueConstraintError("JSON log metrics require unique fixed names and counts")
        names.add(name)


def _fields(timestamp: str, component: str) -> _Fields:
    return {
        "timestamp_utc": timestamp, "level": "INFO", "component": component,
        "source_id": None, "event_id": None, "route_id": None, "target_id": None,
        "delivery_id": None, "attempt_no": None, "error_code": None, "duration_ms": None,
    }


def _encode(fields: _Fields, level: int) -> tuple[int, str]:
    fields["level"] = _LEVEL_NAMES[level]
    return level, json.dumps(fields, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def report_line(report: Report, timestamp: str) -> tuple[int, str]:
    match report:
        case PollingReport():
            fields = _fields(timestamp, "polling")
            fields["source_id"], fields["code"] = report.source_id, report.code
            fields["error_code"] = report.reason
            if report.backlog is not None:
                fields["backlog"] = report.backlog
            match report.code:
                case "summary_shortening_fallback":
                    level = logging.ERROR
                    detail = report.detail
                    assert detail is not None
                    fields["error_code"] = detail.failure_code
                    fields["duration_ms"] = detail.duration_ms
                    fields["fallback"] = True
                    fields["detail"] = {
                        "stage": detail.stage, "failure_code": detail.failure_code,
                        "field": detail.field, "parent_slot": detail.parent_slot,
                        "child_slot": detail.child_slot, "duration_ms": detail.duration_ms,
                        "parent_count": detail.parent_count, "child_count": detail.child_count,
                        "input_bytes": detail.input_bytes, "reply_bytes": detail.reply_bytes,
                        "json_line": detail.json_line, "json_column": detail.json_column,
                        "code": detail.code, "status_code": detail.status_code,
                        "attempts": detail.attempts, "retryable": detail.retryable,
                        "stop_reason": detail.stop_reason,
                        "last_error_code": detail.last_error_code,
                        "retry_after_seconds": detail.retry_after_seconds,
                    }
                case "parent_parse_fallback":
                    level = logging.ERROR
                    fields["error_code"] = "optional_details_invalid"
                    assert report.parent_ordinal is not None
                    fields["parent_ordinal"] = report.parent_ordinal
                case "poll_ok" | "backlog_resumed":
                    level = logging.INFO
                case ("poll_failed" | "fetch_timeout" | "backlog_soft" | "backlog_hard"
                      | "scheduler_failed"):
                    level = logging.WARNING
                case polling_code:
                    assert_never(polling_code)
        case StreamReport():
            fields = _fields(timestamp, "streaming")
            fields["source_id"], fields["code"] = report.source_id, report.code
            fields["error_code"] = report.reason
            if report.backlog is not None:
                fields["backlog"] = report.backlog
            if report.delay_seconds is not None:
                fields["delay_seconds"] = report.delay_seconds
            match report.code:
                case "stream_ok" | "backlog_resumed":
                    level = logging.INFO
                case ("stream_failed" | "stream_ended" | "frame_rejected" | "reconnect_scheduled"
                      | "backlog_soft" | "backlog_hard" | "gap_risk"):
                    level = logging.WARNING
                case stream_code:
                    assert_never(stream_code)
        case RepositoryOutcome():
            fields = _fields(timestamp, "repository")
            fields["source_id"], fields["event_id"] = report.source_id, report.event_id
            fields["route_id"], fields["target_id"] = report.route_id, report.target_id
            fields["delivery_id"], fields["attempt_no"] = report.delivery_id, report.attempt_no
            fields["error_code"], fields["operation"] = report.error_code, report.operation
            fields["affected"], fields["offered"] = report.affected, report.offered
            fields["duplicates"] = report.duplicates
            match report.operation:
                case "commit_batch" | "complete_routing" | "finish_success":
                    level = logging.INFO
                case ("fail_routing" | "finish_failure" | "reject_delivery"
                      | "release_unstarted"):
                    level = logging.WARNING
                case "recover_expired_claims":
                    level = logging.WARNING if report.affected else logging.DEBUG
                case operation:
                    assert_never(operation)
        case unreachable:
            assert_never(unreachable)
    return _encode(fields, level)


def metrics_line(metrics: tuple[tuple[str, int], ...], timestamp: str) -> tuple[int, str]:
    fields = _fields(timestamp, "metrics")
    fields["counts"] = dict(metrics)
    return _encode(fields, logging.INFO)


def phase_line(phase: RuntimePhase, timestamp: str) -> tuple[int, str]:
    fields = _fields(timestamp, "runtime")
    fields["phase"] = phase
    match phase:
        case "starting" | "running" | "stopping" | "stopped":
            level = logging.INFO
        case "failed":
            level = logging.ERROR
            fields["error_code"] = "runtime_failed"
        case unreachable:
            assert_never(unreachable)
    return _encode(fields, level)
