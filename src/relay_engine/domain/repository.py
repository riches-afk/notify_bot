from dataclasses import dataclass

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import DeliveryRequest, SourceBatch


@dataclass(frozen=True, slots=True)
class BatchCommit[DedupPolicy]:
    source_id: str
    batch: SourceBatch
    config_hash: str
    dedup_policy: DedupPolicy


@dataclass(frozen=True, slots=True)
class DeliveryCandidate:
    request: DeliveryRequest
    client_id: str
    config_hash: str


@dataclass(frozen=True, slots=True)
class DeliveryClaim:
    request: DeliveryRequest
    claim_token: str
    attempt_no: int
    client_id: str
    config_hash: str
    cycle_attempt_no: int


def _validate_ids(ids: tuple[str, ...]) -> None:
    if any(not identity.strip() for identity in ids) or len(set(ids)) != len(ids):
        raise ValueConstraintError("delivery query IDs must be nonempty and unique")


def _validate_scan(now_ms: int, limit: int) -> None:
    if now_ms < 0:
        raise ValueConstraintError("delivery query now_ms must be nonnegative")
    if not 1 <= limit <= 1000:
        raise ValueConstraintError("delivery query limit must be between 1 and 1000")


@dataclass(frozen=True, slots=True)
class ClaimQuery:
    now_ms: int
    lease_ms: int
    limit: int
    delivery_ids: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        _validate_scan(self.now_ms, self.limit)
        if self.lease_ms <= 0:
            raise ValueConstraintError("delivery lease_ms must be positive")
        if self.delivery_ids is not None:
            if not self.delivery_ids:
                raise ValueConstraintError("exact delivery IDs must be nonempty when supplied")
            _validate_ids(self.delivery_ids)


@dataclass(frozen=True, slots=True)
class CandidateQuery:
    now_ms: int
    limit: int
    excluded_client_ids: tuple[str, ...] = ()
    excluded_target_ids: tuple[str, ...] = ()
    excluded_delivery_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_scan(self.now_ms, self.limit)
        for ids in (
            self.excluded_client_ids, self.excluded_target_ids, self.excluded_delivery_ids,
        ):
            _validate_ids(ids)
