import json
from datetime import UTC, datetime, timedelta
from typing import Final, TypedDict, assert_never

from relay_engine.domain.diagnostics import (
    AcquisitionDetail,
    DeliveryDetail,
    DiagnosticRecord,
    IngestDetail,
    LifecycleDetail,
    MaintenanceDetail,
    RoutingDetail,
    safe_correlation,
    safe_detail,
)
from relay_engine.domain.errors import ValueConstraintError

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
MAX_DIAGNOSTIC_BYTES: Final = 4096


class _Fields(TypedDict):
    timestamp_utc: str
    timestamp_ms: int
    level: str
    component: str
    run_id: str
    source_id: str | None
    event_id: str | None
    route_id: str | None
    target_id: str | None
    delivery_id: str | None
    processor_id: str | None
    attempt_no: int | None
    stage: str
    outcome: str
    reason: str | None
    duration_ms: int | None
    item_count: int | None
    byte_count: int | None
    content_kind: str | None
    changed: bool | None


def diagnostic_line(record: DiagnosticRecord) -> str:
    if not isinstance(record, DiagnosticRecord):
        raise ValueConstraintError("unsupported diagnostic record")
    checked = DiagnosticRecord(record.run_id, record.timestamp_ms,
                               safe_detail(record.detail), safe_correlation(record.correlation))
    detail, correlation = checked.detail, checked.correlation
    match detail:
        case LifecycleDetail():
            component = "lifecycle"
        case AcquisitionDetail():
            component = "acquisition"
        case IngestDetail():
            component = "ingest"
        case RoutingDetail():
            component = "routing"
        case DeliveryDetail():
            component = "delivery"
        case MaintenanceDetail():
            component = "maintenance"
        case unreachable:
            assert_never(unreachable)
    measured = detail.measurements
    timestamp = (_EPOCH + timedelta(milliseconds=checked.timestamp_ms)).isoformat(
        timespec="milliseconds",
    ).replace("+00:00", "Z")
    fields: _Fields = {
        "timestamp_utc": timestamp, "timestamp_ms": checked.timestamp_ms,
        "level": "DEBUG", "component": component, "run_id": checked.run_id,
        "source_id": correlation.source_id, "event_id": correlation.event_id,
        "route_id": correlation.route_id, "target_id": correlation.target_id,
        "delivery_id": correlation.delivery_id, "processor_id": correlation.processor_id,
        "attempt_no": correlation.attempt_no, "stage": detail.stage,
        "outcome": detail.outcome, "reason": detail.reason,
        "duration_ms": measured.duration_ms, "item_count": measured.item_count,
        "byte_count": measured.byte_count, "content_kind": measured.content_kind,
        "changed": measured.changed,
    }
    line = json.dumps(fields, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    if len(line) + 1 > MAX_DIAGNOSTIC_BYTES:
        raise ValueConstraintError("encoded diagnostic exceeds 4096 bytes")
    return line
