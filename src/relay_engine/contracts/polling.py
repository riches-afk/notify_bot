from dataclasses import dataclass, field
from typing import Literal, Protocol, assert_never

from relay_engine.contracts.repository import DeliveryRepository, InboxRepository
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.polling import SourceErrorCode
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningDetail


class PollingRepository[P](InboxRepository[P], Protocol):
    async def count_backlog(self) -> int: ...


@dataclass(frozen=True, slots=True)
class PollingStorage:
    inbox: PollingRepository[DedupPolicy]
    deliveries: DeliveryRepository


@dataclass(frozen=True, slots=True)
class PollingReport:
    source_id: str | None
    code: Literal[
        "poll_ok", "poll_failed", "fetch_timeout", "backlog_soft", "backlog_hard",
        "backlog_resumed", "scheduler_failed", "parent_parse_fallback",
        "summary_shortening_fallback",
    ]
    reason: SourceErrorCode | None = None
    backlog: int | None = None
    parent_ordinal: int | None = field(default=None, kw_only=True)
    detail: SummaryShorteningDetail | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        match self.code:
            case "parent_parse_fallback":
                if (type(self.parent_ordinal) is not int or not 1 <= self.parent_ordinal <= 100
                        or self.reason is not None or self.backlog is not None
                        or self.detail is not None):
                    raise ValueConstraintError("parent fallback requires only an ordinal in 1..100")
            case "summary_shortening_fallback":
                if (not isinstance(self.detail, SummaryShorteningDetail)
                        or self.reason is not None or self.backlog is not None
                        or self.parent_ordinal is not None):
                    raise ValueConstraintError("summary fallback requires only safe detail")
            case ("poll_ok" | "poll_failed" | "fetch_timeout" | "backlog_soft" | "backlog_hard"
                  | "backlog_resumed" | "scheduler_failed"):
                if self.parent_ordinal is not None:
                    raise ValueConstraintError("parent ordinal requires a parent fallback report")
                if self.detail is not None:
                    raise ValueConstraintError("shortening detail requires a summary fallback")
            case unreachable:
                assert_never(unreachable)


class PollingReporter(Protocol):
    def emit(self, report: PollingReport) -> None:
        """Report synchronously without blocking the caller."""
        ...
