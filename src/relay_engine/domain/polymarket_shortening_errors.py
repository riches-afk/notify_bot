from dataclasses import dataclass
from typing import Final, Literal, get_args

from relay_engine.domain.errors import ValueConstraintError

type SummaryShorteningStage = Literal[
    "input", "call", "reply", "json", "schema", "correspondence", "label", "render",
]
type SummaryShorteningFailureCode = Literal[
    "input_limit", "llm_error", "call_timeout", "incomplete_reply", "reply_limit", "invalid_json",
    "duplicate_key", "schema_invalid", "item_mismatch", "invalid_label", "label_expanded",
    "label_collision", "render_limit",
]
type SummaryShorteningField = Literal[
    "input", "reply", "complete", "finish_reason", "text", "document", "version", "parents",
    "ordinal", "title", "children", "label", "rendered_text", "serialized_event",
]
type SummaryShorteningLlmCode = Literal[
    "invalid_request", "unknown_node", "service_closed", "authentication_failed",
    "permission_denied",
    "quota_exhausted", "rate_limited", "request_rejected", "provider_error", "redirect_rejected",
    "connection_failed", "connection_timeout", "read_timeout", "attempt_timeout", "total_timeout",
    "tls_error", "proxy_error", "invalid_response", "response_too_large", "refused",
    "unsupported_response",
]
type SummaryShorteningStopReason = Literal[
    "non_retryable", "attempts_exhausted", "deadline_exceeded", "retry_after_exceeds_budget",
    "retry_delay_exceeds_budget", "retry_after_unusable",
]
_MAX_MEASUREMENT: Final = 2**63 - 1


def _count(value: int | None, maximum: int = _MAX_MEASUREMENT, minimum: int = 0) -> None:
    if value is not None and (type(value) is not int or not minimum <= value <= maximum):
        raise ValueConstraintError("summary shortening measurement is outside safe integer bounds")


@dataclass(frozen=True, slots=True, kw_only=True)
class SummaryShorteningDetail:
    stage: SummaryShorteningStage
    failure_code: SummaryShorteningFailureCode
    field: SummaryShorteningField | None = None
    parent_slot: int | None = None
    child_slot: int | None = None
    duration_ms: int | None = None
    parent_count: int | None = None
    child_count: int | None = None
    input_bytes: int | None = None
    reply_bytes: int | None = None
    json_line: int | None = None
    json_column: int | None = None
    code: SummaryShorteningLlmCode | None = None
    status_code: int | None = None
    attempts: int | None = None
    retryable: bool | None = None
    stop_reason: SummaryShorteningStopReason | None = None
    last_error_code: SummaryShorteningLlmCode | None = None
    retry_after_seconds: float | None = None

    def __post_init__(self) -> None:
        for value, inventory in (
            (self.stage, get_args(SummaryShorteningStage.__value__)),
            (self.failure_code, get_args(SummaryShorteningFailureCode.__value__)),
        ):
            if type(value) is not str or value not in inventory:
                raise ValueConstraintError("unsupported summary shortening category")
        for optional_value, optional_inventory in (
            (self.field, get_args(SummaryShorteningField.__value__)),
            (self.code, get_args(SummaryShorteningLlmCode.__value__)),
            (self.last_error_code, get_args(SummaryShorteningLlmCode.__value__)),
            (self.stop_reason, get_args(SummaryShorteningStopReason.__value__)),
        ):
            if optional_value is not None and (
                type(optional_value) is not str or optional_value not in optional_inventory
            ):
                raise ValueConstraintError("unsupported summary shortening category")
        _count(self.parent_slot, 10, 1)
        _count(self.child_slot, 3, 1)
        if self.child_slot is not None and self.parent_slot is None:
            raise ValueConstraintError("summary shortening child slot requires a parent slot")
        _count(self.parent_count, 10)
        _count(self.child_count, 30)
        for count in (self.duration_ms, self.input_bytes, self.reply_bytes, self.attempts):
            _count(count)
        for coordinate in (self.json_line, self.json_column):
            _count(coordinate, minimum=1)
        _count(self.status_code, 599, 100)
        if self.retryable is not None and type(self.retryable) is not bool:
            raise ValueConstraintError("summary shortening retryable observation must be boolean")
        if self.retry_after_seconds is not None and (
            type(self.retry_after_seconds) not in (int, float)
            or not 0 <= self.retry_after_seconds <= _MAX_MEASUREMENT
        ):
            raise ValueConstraintError("summary shortening retry delay must be finite and bounded")


@dataclass(slots=True)
class SummaryShorteningError(Exception):
    detail: SummaryShorteningDetail

    def __str__(self) -> str:
        return "Polymarket summary shortening failed"
