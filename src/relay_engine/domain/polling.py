from dataclasses import dataclass
from math import isfinite
from typing import Literal

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy


@dataclass(frozen=True, slots=True)
class PollBinding:
    source_id: str
    config_hash: str
    dedup_policy: DedupPolicy
    timeout_seconds: float = 15

    def __post_init__(self) -> None:
        if not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueConstraintError("poll timeout must be finite and positive")


type SourceErrorCode = Literal["request", "response", "decode", "mapping", "checkpoint", "limit"]
type SchedulerErrorCode = Literal["job", "shutdown", "callback"]


@dataclass(slots=True)
class SourceError(Exception):
    code: SourceErrorCode

    def __str__(self) -> str:
        return self.code


@dataclass(slots=True)
class SourceFinalizationError(SourceError):
    code: Literal["limit"] = "limit"


@dataclass(slots=True)
class SchedulerError(Exception):
    code: SchedulerErrorCode

    def __str__(self) -> str:
        return self.code
