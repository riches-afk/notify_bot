from collections.abc import Callable
from typing import Literal, assert_never

from relay_engine.application.diagnostics import NullDiagnostics
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.diagnostics import (
    DeliveryDetail,
    DiagnosticCorrelation,
    DiagnosticMeasurements,
    DiagnosticOutcome,
    DiagnosticReason,
    bounded_identifier,
)
from relay_engine.domain.errors import SendError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import ClaimQuery, DeliveryCandidate, DeliveryClaim

type DeliveryStage = Literal["admission", "claim", "send", "settle", "release", "recover"]
type DeliveryIdentity = DeliveryCandidate | DeliveryClaim


class DeliveryDiagnostics:
    """A successful settle record acknowledges the call, not a remote delivery outcome.

    Settle reasons identify requests: response is success, destination is failure/rejection,
    timeout is unknown failure. An ACK reveals no retry schedule or DLQ creation.
    """

    def __init__(
        self, repository: DeliveryRepository, observer: DiagnosticObserver | None,
        monotonic: Callable[[], float],
    ) -> None:
        self._repository = repository
        self._observer = observer if observer is not None else NullDiagnostics()
        self._monotonic = monotonic

    def start(self) -> float | None:
        return self._monotonic() if self._observer.enabled else None

    def emit(
        self, stage: DeliveryStage, outcome: DiagnosticOutcome,
        identity: DeliveryIdentity | None = None, *, reason: DiagnosticReason | None = None,
        started: float | None = None, item_count: int | None = None, changed: bool | None = None,
    ) -> None:
        if not self._observer.enabled:
            return
        correlation = None
        content_kind = None
        if identity is not None:
            request = identity.request
            attempt_no: int | None
            match identity:
                case DeliveryClaim():
                    attempt_no = identity.attempt_no
                case DeliveryCandidate():
                    attempt_no = None
                case unreachable:
                    assert_never(unreachable)
            correlation = DiagnosticCorrelation(
                event_id=bounded_identifier(request.event_id),
                route_id=bounded_identifier(request.route_id),
                target_id=bounded_identifier(request.target_id),
                delivery_id=bounded_identifier(request.delivery_id),
                attempt_no=attempt_no,
            )
            content_kind = request.content.kind
        self._observer.emit(DeliveryDetail(
            stage, outcome, reason, DiagnosticMeasurements(
                duration_ms=(max(0, int((self._monotonic() - started) * 1000))
                             if started is not None else None),
                item_count=item_count, content_kind=content_kind, changed=changed,
            ),
        ), correlation=correlation)

    async def recover(self, now_ms: int, excluded: tuple[str, ...]) -> int:
        started = self.start()
        recovered = await self._repository.recover_expired_claims(
            now_ms, excluded_delivery_ids=excluded,
        )
        self.emit("recover", "succeeded", reason="lease", started=started, item_count=recovered)
        return recovered

    async def claim(
        self, query: ClaimQuery, candidate: DeliveryCandidate,
    ) -> tuple[DeliveryClaim, ...]:
        started = self.start()
        self.emit("claim", "started", candidate, reason="request")
        claims = await self._repository.claim_due(query)
        self.emit("claim", "succeeded" if claims else "skipped",
                  claims[0] if claims else candidate, reason="response" if claims else "empty",
                  started=started, item_count=len(claims))
        return claims

    async def reject(self, candidate: DeliveryCandidate, error: SendError) -> bool:
        self.emit("admission", "failed", candidate, reason="destination")
        started = self.start()
        self.emit("settle", "started", candidate, reason="destination")
        acknowledged = await self._repository.reject_delivery(candidate, error)
        self.emit("settle", "succeeded" if acknowledged else "skipped", candidate,
                  reason="destination", started=started, changed=acknowledged)
        return acknowledged

    async def success(self, claim: DeliveryClaim, result: SendResult) -> bool:
        started = self.start()
        self.emit("settle", "started", claim, reason="response")
        acknowledged = await self._repository.finish_success(claim, result)
        self.emit("settle", "succeeded" if acknowledged else "skipped", claim,
                  reason="response", started=started, changed=acknowledged)
        return acknowledged

    async def failure(self, claim: DeliveryClaim, error: SendError) -> bool:
        reason: DiagnosticReason = "timeout" if error.code == "send_timeout" else "destination"
        started = self.start()
        self.emit("settle", "started", claim, reason=reason)
        acknowledged = await self._repository.finish_failure(claim, error)
        self.emit("settle", "succeeded" if acknowledged else "skipped", claim,
                  reason=reason, started=started, changed=acknowledged)
        return acknowledged

    async def release(self, claim: DeliveryClaim) -> bool:
        started = self.start()
        self.emit("release", "started", claim, reason="request")
        acknowledged = await self._repository.release_unstarted(claim)
        self.emit("release", "succeeded" if acknowledged else "skipped", claim,
                  reason="response", started=started, changed=acknowledged)
        return acknowledged
