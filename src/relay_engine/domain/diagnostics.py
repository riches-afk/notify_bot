from dataclasses import dataclass
from re import fullmatch
from typing import ClassVar, Final, Literal, assert_never

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import ContentKind

MAX_DIAGNOSTIC_COUNT: Final = 2**63 - 1
type DiagnosticOutcome = Literal[
    "started", "succeeded", "skipped", "failed", "cancelled", "unknown",
]
type DiagnosticReason = Literal[
    "shutdown", "timeout", "backpressure", "limit", "empty", "duplicate", "filtered",
    "request", "response", "decode", "mapping", "checkpoint", "disconnect",
    "snapshot", "processor", "destination", "retry", "lease", "storage", "fatal",
]


def bounded_identifier(value: str) -> str | None:
    """Preserve bounded configured/engine IDs; omit others without coercion or truncation."""
    if (type(value) is str and 1 <= len(value) <= 64
            and fullmatch(r"[A-Za-z0-9_-]+", value) is not None):
        return value
    return None


def validate_identifier(value: str) -> None:
    if bounded_identifier(value) is None:
        raise ValueConstraintError("diagnostic IDs require 1..64 safe ASCII characters")


def _count(value: int | None) -> None:
    if value is not None and (type(value) is not int or not 0 <= value <= MAX_DIAGNOSTIC_COUNT):
        raise ValueConstraintError("diagnostic measurements require bounded nonnegative integers")


@dataclass(frozen=True, slots=True)
class DiagnosticCorrelation:
    """Configured IDs and engine-owned IDs only; never upstream IDs or checkpoint values."""

    source_id: str | None = None
    event_id: str | None = None
    route_id: str | None = None
    target_id: str | None = None
    delivery_id: str | None = None
    processor_id: str | None = None
    attempt_no: int | None = None

    def __post_init__(self) -> None:
        for identity in (self.source_id, self.event_id, self.route_id, self.target_id,
                         self.delivery_id, self.processor_id):
            if identity is not None:
                validate_identifier(identity)
        _count(self.attempt_no)


@dataclass(frozen=True, slots=True)
class DiagnosticMeasurements:
    """Measured elapsed milliseconds, counts, content kind and a phase-specific change flag."""

    duration_ms: int | None = None
    item_count: int | None = None
    byte_count: int | None = None
    content_kind: ContentKind | None = None
    changed: bool | None = None

    def __post_init__(self) -> None:
        for value in (self.duration_ms, self.item_count, self.byte_count):
            _count(value)
        if self.content_kind is not None and (
            type(self.content_kind) is not str or self.content_kind not in ("text", "json")
        ):
            raise ValueConstraintError("diagnostic content kind must be text or json")
        if self.changed is not None and type(self.changed) is not bool:
            raise ValueConstraintError("diagnostic change flag must be boolean")


@dataclass(frozen=True, slots=True)
class _PhaseDetail:
    stage: str
    outcome: DiagnosticOutcome = "succeeded"
    reason: DiagnosticReason | None = None
    measurements: DiagnosticMeasurements = DiagnosticMeasurements()
    _stages: ClassVar[tuple[str, ...]] = ()

    def __post_init__(self) -> None:
        if type(self.stage) is not str or self.stage not in self._stages:
            raise ValueConstraintError("unsupported diagnostic stage")
        if type(self.outcome) is not str or self.outcome not in (
            "started", "succeeded", "skipped", "failed", "cancelled", "unknown",
        ):
            raise ValueConstraintError("unsupported diagnostic outcome")
        if self.reason is not None and (type(self.reason) is not str or self.reason not in (
            "shutdown", "timeout", "backpressure", "limit", "empty", "duplicate", "filtered",
            "request", "response", "decode", "mapping", "checkpoint", "disconnect",
            "snapshot", "processor", "destination", "retry", "lease", "storage", "fatal",
        )):
            raise ValueConstraintError("unsupported diagnostic reason")


@dataclass(frozen=True, slots=True)
class LifecycleDetail(_PhaseDetail):
    stage: Literal[
        "beginning", "configuration", "preflight", "session", "running", "stopping",
        "admission_closed", "grace_expired", "cancel_requested", "cleanup", "drained",
    ]
    _stages = (
        "beginning", "configuration", "preflight", "session", "running", "stopping",
        "admission_closed", "grace_expired", "cancel_requested", "cleanup", "drained",
    )


@dataclass(frozen=True, slots=True)
class AcquisitionDetail(_PhaseDetail):
    stage: Literal["fetch", "connect", "frame", "reconnect", "backpressure"]
    _stages = ("fetch", "connect", "frame", "reconnect", "backpressure")


@dataclass(frozen=True, slots=True)
class IngestDetail(_PhaseDetail):
    stage: Literal["admit", "commit"]
    _stages = ("admit", "commit")


@dataclass(frozen=True, slots=True)
class RoutingDetail(_PhaseDetail):
    stage: Literal["snapshot", "route", "processor", "fanout"]
    _stages = ("snapshot", "route", "processor", "fanout")


@dataclass(frozen=True, slots=True)
class DeliveryDetail(_PhaseDetail):
    stage: Literal["admission", "claim", "send", "settle", "release", "recover"]
    _stages = ("admission", "claim", "send", "settle", "release", "recover")


@dataclass(frozen=True, slots=True)
class MaintenanceDetail(_PhaseDetail):
    stage: Literal["backlog", "retention", "metrics"]
    _stages = ("backlog", "retention", "metrics")


type PhaseDetail = (
    LifecycleDetail | AcquisitionDetail | IngestDetail | RoutingDetail
    | DeliveryDetail | MaintenanceDetail
)


def safe_correlation(value: DiagnosticCorrelation) -> DiagnosticCorrelation:
    if not isinstance(value, DiagnosticCorrelation):
        raise ValueConstraintError("unsupported diagnostic correlation")
    return DiagnosticCorrelation(value.source_id, value.event_id, value.route_id,
                                 value.target_id, value.delivery_id, value.processor_id,
                                 value.attempt_no)


def safe_detail(value: PhaseDetail) -> PhaseDetail:
    """Copy only closed fields, excluding subclass/private state and validating runtime values."""
    if not isinstance(value, (
        LifecycleDetail, AcquisitionDetail, IngestDetail, RoutingDetail,
        DeliveryDetail, MaintenanceDetail,
    )):
        raise ValueConstraintError("unsupported diagnostic detail")
    measured = value.measurements
    if not isinstance(measured, DiagnosticMeasurements):
        raise ValueConstraintError("unsupported diagnostic measurements")
    measured = DiagnosticMeasurements(
        measured.duration_ms, measured.item_count, measured.byte_count,
        measured.content_kind, measured.changed,
    )
    match value:
        case LifecycleDetail():
            return LifecycleDetail(value.stage, value.outcome, value.reason, measured)
        case AcquisitionDetail():
            return AcquisitionDetail(value.stage, value.outcome, value.reason, measured)
        case IngestDetail():
            return IngestDetail(value.stage, value.outcome, value.reason, measured)
        case RoutingDetail():
            return RoutingDetail(value.stage, value.outcome, value.reason, measured)
        case DeliveryDetail():
            return DeliveryDetail(value.stage, value.outcome, value.reason, measured)
        case MaintenanceDetail():
            return MaintenanceDetail(value.stage, value.outcome, value.reason, measured)
        case unreachable:
            assert_never(unreachable)


@dataclass(frozen=True, slots=True)
class DiagnosticRecord:
    run_id: str
    timestamp_ms: int
    detail: PhaseDetail
    correlation: DiagnosticCorrelation

    def __post_init__(self) -> None:
        validate_identifier(self.run_id)
        if type(self.timestamp_ms) is not int or not 0 <= self.timestamp_ms <= 253402300799999:
            raise ValueConstraintError("diagnostic timestamp is outside supported UTC bounds")
