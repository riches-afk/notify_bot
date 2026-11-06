from dataclasses import dataclass

from relay_engine.domain.models import DeliveryRequest, SourceBatch


@dataclass(frozen=True, slots=True)
class BatchCommit[DedupPolicy]:
    source_id: str
    batch: SourceBatch
    config_hash: str
    dedup_policy: DedupPolicy


@dataclass(frozen=True, slots=True)
class DeliveryClaim:
    request: DeliveryRequest
    claim_token: str
    attempt_no: int


@dataclass(frozen=True, slots=True)
class ClaimQuery:
    now_ms: int
    lease_ms: int
    limit: int
