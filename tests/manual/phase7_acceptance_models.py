from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from relay_engine.domain.runtime_status import SourceStatus
from tests.manual.process_rss import RssSample


class AcceptanceOptions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    relay_path: Path
    events_per_source: int = Field(default=5000, ge=2, le=5000)
    first_per_source: int = Field(default=1000, ge=1, le=4999)
    deadline_seconds: float = Field(default=1800, gt=0, le=1800, allow_inf_nan=False)

    @model_validator(mode="after")
    def staged_range(self) -> Self:
        if self.first_per_source >= self.events_per_source:
            raise AcceptanceFailure("stage_options")
        return self


type FailureCode = Literal[
    "stage_options", "durable_counts", "event_identity", "delivery_identity",
    "receipt_identity", "deadline", "child_exit", "origin_receipt", "source_status",
    "rss_budget", "fixture_errors", "cold_health", "artifact_root", "io", "validation",
]


@dataclass(slots=True)
class AcceptanceFailure(Exception):
    code: FailureCode
    stdout_tail: str = ""
    stderr_tail: str = ""

    def __str__(self) -> str:
        return self.code


class FrozenReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class DurableCounts(FrozenReport):
    events: int
    routed: int
    deliveries: int
    succeeded: int
    backlog: int
    attempts: int
    unsettled_or_failed: int
    dlq: int

    def drained(self, per_source: int) -> bool:
        return (
            self.events == self.routed == 2 * per_source
            and self.deliveries == self.succeeded == self.attempts == 4 * per_source
            and self.backlog == self.unsettled_or_failed == self.dlq == 0
        )


class Reconciliation(FrozenReport):
    events: int
    deliveries: int
    durable_attempts: int
    receipts: int
    distinct_receipt_deliveries: int
    wire_attempts: int
    backlog: int
    dlq: int
    event_digest: str
    delivery_digest: str
    receipt_digest: str


class OriginReceipt(FrozenReport):
    phase: Literal["created", "atexit"]
    result: Literal["PASS", "FAIL"]
    pid: int = Field(gt=0)
    root_binding: str = Field(pattern=r"^[0-9a-f]{64}$")
    module_count: int = Field(ge=0)
    origins_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class AcceptanceReport(FrozenReport):
    result: Literal["PASS"] = "PASS"
    scope: Literal["declared_10000", "small"]
    events_per_source: int
    first_per_source: int
    input_padding_bytes: int = 768
    input_cap_bytes: int = 1024
    deadline_seconds: float
    peak_limit_bytes: int = 512 * 1024 * 1024
    tail_limit_bytes: int = 32 * 1024 * 1024
    first: Reconciliation
    final: Reconciliation
    rss_first: RssSample
    rss_final: RssSample
    rss_peak_bytes: int
    rss_growth_bytes: int
    rss_samples: int
    elapsed_seconds: float
    returncode: int
    signals_sent: int
    forced_kill: bool
    deadline_expired: bool
    unexpected_exit: bool
    cold_healthy: bool
    snapshot_source_clock: Literal["live_sidecar"] = "live_sidecar"
    sources: tuple[SourceStatus, ...]
    sidecar_run_id: str
    sidecar_config_hash: str
    created_origins: OriginReceipt
    origins: OriginReceipt
    http_generated: int
    websocket_wire_frames: int
    sdk_wire_attempts: int


@dataclass(frozen=True, slots=True)
class AcceptanceEvidence:
    database: Path
    receipts: Path
    report: AcceptanceReport
