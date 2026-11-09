from dataclasses import dataclass
from typing import ClassVar, Literal, assert_never

from pydantic import ConfigDict

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import RuntimeSnapshot

type EventStatus = Literal["pending", "routed", "dead"]
type DeliveryStatus = Literal["pending", "sending", "retry", "succeeded", "dead"]


def _nonnegative(*values: int) -> None:
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueConstraintError("operations measurements must be nonnegative integers")


@dataclass(frozen=True, slots=True)
class StorageFootprint:
    """Filesystem observations sampled separately from the database read transaction."""

    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    sampled_at_ms: int
    database_bytes: int
    wal_bytes: int
    free_bytes: int
    provenance: Literal["filesystem"] = "filesystem"

    def __post_init__(self) -> None:
        _nonnegative(self.sampled_at_ms, self.database_bytes, self.wal_bytes, self.free_bytes)


@dataclass(frozen=True, slots=True)
class DatabaseSample:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    as_of_ms: int
    pending_events: int
    routed_events: int
    dead_events: int
    pending_deliveries: int
    sending_deliveries: int
    retry_deliveries: int
    succeeded_deliveries: int
    dead_deliveries: int
    open_routing_dlq: int
    open_delivery_dlq: int
    oldest_pending_at_ms: int | None
    footprint: StorageFootprint

    def __post_init__(self) -> None:
        _nonnegative(
            self.as_of_ms, self.pending_events, self.routed_events, self.dead_events,
            self.pending_deliveries, self.sending_deliveries, self.retry_deliveries,
            self.succeeded_deliveries, self.dead_deliveries,
            self.open_routing_dlq, self.open_delivery_dlq,
        )
        if self.oldest_pending_at_ms is not None:
            _nonnegative(self.oldest_pending_at_ms)


@dataclass(frozen=True, slots=True)
class QueueItem:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    kind: Literal["routing", "delivery"]
    id: str
    event_id: str
    status: EventStatus | DeliveryStatus
    next_attempt_at_ms: int
    attempts: int

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.event_id.strip():
            raise ValueConstraintError("queue identities must be nonempty")
        _nonnegative(self.next_attempt_at_ms, self.attempts)
        match self.kind:
            case "routing":
                compatible = self.status == "pending"
            case "delivery":
                compatible = self.status in ("pending", "sending", "retry")
            case unreachable:
                assert_never(unreachable)
        if not compatible:
            raise ValueConstraintError("queue status must describe active work of its kind")


@dataclass(frozen=True, slots=True)
class StatusReport:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    database: DatabaseSample
    runtime: RuntimeSnapshot | None
    healthy: bool
