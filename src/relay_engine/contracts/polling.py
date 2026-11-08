from dataclasses import dataclass
from typing import Literal, Protocol

from relay_engine.contracts.repository import DeliveryRepository, InboxRepository
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.polling import SourceErrorCode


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
        "backlog_resumed", "scheduler_failed",
    ]
    reason: SourceErrorCode | None = None
    backlog: int | None = None


class PollingReporter(Protocol):
    def emit(self, report: PollingReport) -> None:
        """Report synchronously without blocking the caller."""
        ...
