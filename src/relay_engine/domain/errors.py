from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class ConfigurationError(Exception):
    path: str
    reason: str

    def __str__(self) -> str:
        return f"invalid configuration at {self.path}: {self.reason}"


@dataclass(frozen=True, slots=True)
class ValueConstraintError(ValueError):
    reason: str

    def __str__(self) -> str:
        return self.reason


type SendErrorCategory = Literal["transient", "rate_limited", "permanent", "unknown"]


@dataclass(frozen=True, slots=True)
class SendError(Exception):
    category: SendErrorCategory
    retry_after_seconds: float | None = None

    def __str__(self) -> str:
        return f"delivery failed: {self.category}"
