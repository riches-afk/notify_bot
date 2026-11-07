from pathlib import Path
from typing import Protocol

from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import DeliveryIntent, InboundMessage, JsonValue, SendResult
from relay_engine.domain.repository import (
    BatchCommit,
    CandidateQuery,
    ClaimQuery,
    DeliveryCandidate,
    DeliveryClaim,
)
from relay_engine.domain.routing_errors import RoutingFailure


class DurableInboxRepository[DedupPolicy](Protocol):
    async def get_checkpoint(self, source_id: str) -> JsonValue: ...

    async def commit_batch(self, commit: BatchCommit[DedupPolicy]) -> int: ...

    async def list_due_events(self, now_ms: int, limit: int) -> tuple[InboundMessage, ...]: ...

    async def persist_snapshot(self, snapshot: RoutingSnapshot) -> None: ...

    async def load_snapshot(self, config_hash: str) -> RoutingSnapshot | None: ...

    async def backup(self, destination: Path) -> None: ...


class InboxRepository[DedupPolicy](DurableInboxRepository[DedupPolicy], Protocol):
    async def complete_routing(
        self, event_id: str, intents: tuple[DeliveryIntent, ...]
    ) -> None: ...

    async def fail_routing(self, event_id: str, failure: RoutingFailure) -> None: ...

    async def read_snapshot_for_routing(self, config_hash: str) -> RoutingSnapshot | None: ...


class DeliveryRepository(Protocol):
    async def list_due_candidates(self, query: CandidateQuery) -> tuple[DeliveryCandidate, ...]: ...

    async def read_snapshot_for_delivery(self, config_hash: str) -> RoutingSnapshot | None: ...

    async def claim_due(self, query: ClaimQuery) -> tuple[DeliveryClaim, ...]: ...

    async def finish_success(self, claim: DeliveryClaim, result: SendResult) -> bool:
        """CAS on sending status and token; lease expiration alone does not invalidate a result."""
        ...

    async def finish_failure(self, claim: DeliveryClaim, error: SendError) -> bool:
        """Use the same CAS; unknown attempt outcomes remain unknown even when delivery dies."""
        ...

    async def reject_delivery(self, candidate: DeliveryCandidate, error: SendError) -> bool:
        """Record a permanent preflight failure without creating an attempt."""
        ...

    async def release_unstarted(self, claim: DeliveryClaim) -> bool:
        """Release only before Client.send, refunding the cycle budget once under token CAS."""
        ...

    async def recover_expired_claims(
        self, now_ms: int, *, limit: int = 1000, excluded_delivery_ids: tuple[str, ...] = (),
    ) -> int: ...
