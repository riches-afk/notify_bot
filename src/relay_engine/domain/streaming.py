from dataclasses import dataclass
from typing import Literal

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy


@dataclass(frozen=True, slots=True)
class StreamPolicy:
    replay: Literal["none", "checkpoint"] = "none"
    reconnect_max_seconds: int = 60

    def __post_init__(self) -> None:
        if type(self.reconnect_max_seconds) is not int or not 1 <= self.reconnect_max_seconds <= 60:
            raise ValueConstraintError("reconnect_max_seconds must be an integer from 1 to 60")


@dataclass(frozen=True, slots=True)
class StreamBinding:
    source_id: str
    config_hash: str
    dedup_policy: DedupPolicy
    policy: StreamPolicy = StreamPolicy()


type FrameRejectionReason = Literal["decode", "mapping", "limit"]
