from relay_engine.contracts.observability import OutcomeObserver
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.delivery_errors import DeliveryErrorCode
from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import (
    CandidateQuery,
    ClaimQuery,
    DeliveryCandidate,
    DeliveryClaim,
)
from relay_engine.domain.runtime_status import RepositoryOperation, RepositoryOutcome


def _claim_outcome(
    operation: RepositoryOperation, claim: DeliveryClaim,
    error_code: DeliveryErrorCode | None = None,
) -> RepositoryOutcome:
    request = claim.request
    return RepositoryOutcome(
        operation, 1, event_id=request.event_id, route_id=request.route_id,
        target_id=request.target_id, delivery_id=request.delivery_id,
        attempt_no=claim.attempt_no, error_code=error_code,
    )


class ObservedDeliveryRepository:
    def __init__(self, inner: DeliveryRepository, observer: OutcomeObserver) -> None:
        self._inner = inner
        self._observer = observer

    async def list_due_candidates(self, query: CandidateQuery) -> tuple[DeliveryCandidate, ...]:
        return await self._inner.list_due_candidates(query)

    async def read_snapshot_for_delivery(self, config_hash: str) -> RoutingSnapshot | None:
        return await self._inner.read_snapshot_for_delivery(config_hash)

    async def claim_due(self, query: ClaimQuery) -> tuple[DeliveryClaim, ...]:
        return await self._inner.claim_due(query)

    async def finish_success(self, claim: DeliveryClaim, result: SendResult) -> bool:
        acknowledged = await self._inner.finish_success(claim, result)
        if acknowledged:
            self._observer.emit(_claim_outcome("finish_success", claim))
        return acknowledged

    async def finish_failure(self, claim: DeliveryClaim, error: SendError) -> bool:
        acknowledged = await self._inner.finish_failure(claim, error)
        if acknowledged:
            self._observer.emit(_claim_outcome("finish_failure", claim, error.code))
        return acknowledged

    async def reject_delivery(self, candidate: DeliveryCandidate, error: SendError) -> bool:
        acknowledged = await self._inner.reject_delivery(candidate, error)
        if acknowledged:
            request = candidate.request
            self._observer.emit(RepositoryOutcome(
                "reject_delivery", 1, event_id=request.event_id, route_id=request.route_id,
                target_id=request.target_id, delivery_id=request.delivery_id, error_code=error.code,
            ))
        return acknowledged

    async def release_unstarted(self, claim: DeliveryClaim) -> bool:
        acknowledged = await self._inner.release_unstarted(claim)
        if acknowledged:
            self._observer.emit(_claim_outcome("release_unstarted", claim, "send_not_started"))
        return acknowledged

    async def recover_expired_claims(
        self, now_ms: int, *, limit: int = 1000, excluded_delivery_ids: tuple[str, ...] = (),
    ) -> int:
        recovered = await self._inner.recover_expired_claims(
            now_ms, limit=limit, excluded_delivery_ids=excluded_delivery_ids,
        )
        self._observer.emit(RepositoryOutcome("recover_expired_claims", recovered))
        return recovered
