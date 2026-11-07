from collections.abc import Mapping
from dataclasses import dataclass, field
from re import fullmatch
from types import MappingProxyType
from typing import Final, Literal, assert_never

from relay_engine.domain.delivery_errors import DELIVERY_ERROR_SUMMARIES, DeliveryErrorCode
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import DeliveryRequest
from relay_engine.domain.routing_errors import RoutingErrorCode

type DeadLetterOriginKind = Literal["routing", "delivery"]
type DeadLetterState = Literal["open", "requeued"]
type DeliveryAttemptOutcome = Literal["started", "success", "retry", "dead", "unknown"]
type RoutingOriginStatus = Literal["pending", "routed", "dead"]
type DeliveryOriginStatus = Literal["pending", "sending", "retry", "succeeded", "dead"]
type DeadLetterReasonCode = DeliveryErrorCode | RoutingErrorCode
type RequeueResult = Literal["requeued", "already_requeued", "not_found", "conflict"]

_ROUTING_SUMMARIES: Final[Mapping[RoutingErrorCode, str]] = MappingProxyType({
    "processor_input_kind": "processor does not support the input content kind",
    "template_missing_field": "routing template requires a missing field",
    "processor_failed": "routing processor evaluation failed",
    "plugin_missing": "routing snapshot references an unavailable plugin",
    "plugin_incompatible": "routing snapshot references an incompatible plugin",
    "snapshot_missing": "routing snapshot is unavailable",
    "snapshot_incompatible": "routing snapshot is invalid or incompatible",
})
_SUMMARIES: Final[Mapping[DeadLetterReasonCode, str]] = MappingProxyType({
    code: summary for code, summary in (
        *DELIVERY_ERROR_SUMMARIES.items(), *_ROUTING_SUMMARIES.items(),
    )
})


@dataclass(frozen=True, slots=True, kw_only=True)
class DeadLetterSummary:
    id: str
    origin_kind: DeadLetterOriginKind
    origin_id: str
    reason_code: DeadLetterReasonCode
    created_at_ms: int
    requeued_at_ms: int | None
    requeue_count: int
    state: DeadLetterState

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.origin_id.strip():
            raise ValueConstraintError("dead-letter identities must be nonempty")
        if self.created_at_ms < 0 or self.requeue_count < 0:
            raise ValueConstraintError("dead-letter timestamp and count must be nonnegative")
        if self.requeued_at_ms is not None and self.requeued_at_ms < self.created_at_ms:
            raise ValueConstraintError("dead-letter requeue must not precede creation")
        match self.origin_kind:
            case "routing":
                compatible = self.reason_code in _ROUTING_SUMMARIES
            case "delivery":
                compatible = self.reason_code in DELIVERY_ERROR_SUMMARIES
            case unreachable:
                assert_never(unreachable)
        if not compatible:
            raise ValueConstraintError("dead-letter reason code is incompatible with its origin")

    @property
    def error_summary(self) -> str:
        return _SUMMARIES[self.reason_code]


@dataclass(frozen=True, slots=True)
class DeliveryAttemptView:
    attempt_no: int
    started_at_ms: int
    finished_at_ms: int | None
    outcome: DeliveryAttemptOutcome
    error_code: DeliveryErrorCode | None = None

    def __post_init__(self) -> None:
        if self.attempt_no < 1 or self.started_at_ms < 0:
            raise ValueConstraintError("attempt ordinal must be positive and timestamp nonnegative")
        if self.finished_at_ms is not None and self.finished_at_ms < self.started_at_ms:
            raise ValueConstraintError("attempt completion must not precede its start")

    @property
    def error_summary(self) -> str | None:
        if self.error_code is None:
            return None
        return DELIVERY_ERROR_SUMMARIES[self.error_code]


@dataclass(frozen=True, slots=True)
class DeadLetterDetail:
    summary: DeadLetterSummary
    origin_status: RoutingOriginStatus | DeliveryOriginStatus | None
    route_attempts: int | None
    attempts: tuple[DeliveryAttemptView, ...]
    total_attempts: int

    def __post_init__(self) -> None:
        if len(self.attempts) > 100 or self.total_attempts < len(self.attempts):
            raise ValueConstraintError("attempt window must fit its total and limit 100")
        if self.route_attempts is not None and self.route_attempts < 0:
            raise ValueConstraintError("routing attempt count must be nonnegative")
        match self.summary.origin_kind:
            case "routing":
                if self.attempts or self.total_attempts:
                    raise ValueConstraintError("routing origins have no delivery attempt history")
                if self.origin_status not in (None, "pending", "routed", "dead"):
                    raise ValueConstraintError("routing origin status is incompatible")
                if self.origin_status is not None and self.route_attempts is None:
                    raise ValueConstraintError("existing routing origins require an attempt count")
            case "delivery":
                if self.route_attempts is not None:
                    raise ValueConstraintError("delivery origins have no routing attempt count")
                if self.origin_status not in (
                    None, "pending", "sending", "retry", "succeeded", "dead",
                ):
                    raise ValueConstraintError("delivery origin status is incompatible")
            case unreachable:
                assert_never(unreachable)

    @property
    def attempts_truncated(self) -> bool:
        return self.total_attempts > len(self.attempts)

    @property
    def omitted_attempts(self) -> int:
        return self.total_attempts - len(self.attempts)


@dataclass(frozen=True, slots=True, kw_only=True)
class RoutingRequeueContext:
    dead_letter_id: str
    dead_letter_state: DeadLetterState
    origin_id: str
    origin_status: RoutingOriginStatus
    config_hash: str
    snapshot: RoutingSnapshot | None
    kind: Literal["routing"] = field(default="routing", init=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class DeliveryRequeueContext:
    dead_letter_id: str
    dead_letter_state: DeadLetterState
    origin_id: str
    origin_status: DeliveryOriginStatus
    config_hash: str
    snapshot: RoutingSnapshot | None
    client_id: str
    request: DeliveryRequest
    kind: Literal["delivery"] = field(default="delivery", init=False)

    def __post_init__(self) -> None:
        if self.origin_id != self.request.delivery_id:
            raise ValueConstraintError("delivery requeue context must match its request identity")


type RequeueContext = RoutingRequeueContext | DeliveryRequeueContext


@dataclass(frozen=True, slots=True)
class RequeueRequest:
    dead_letter_id: str
    origin_kind: DeadLetterOriginKind
    origin_id: str
    config_hash: str

    def __post_init__(self) -> None:
        if not self.dead_letter_id.strip() or not self.origin_id.strip():
            raise ValueConstraintError("requeue identities must be nonempty")
        if fullmatch(r"[0-9a-f]{64}", self.config_hash) is None:
            raise ValueConstraintError("requeue config_hash must be a lowercase SHA-256 hex digest")
