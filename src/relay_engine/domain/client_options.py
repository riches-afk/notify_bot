from dataclasses import dataclass
from math import isfinite
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from relay_engine.domain.errors import ValueConstraintError


class _OptionsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AppriseOptions(_OptionsModel):
    timeout_seconds: int = Field(default=15, gt=0)
    internal_retries: Literal[0] = 0
    max_concurrency: int = Field(default=2, gt=0)


@dataclass(frozen=True, slots=True)
class ClientExecutionPolicy:
    timeout_seconds: float
    max_concurrency: int

    def __post_init__(self) -> None:
        if not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueConstraintError("client timeout_seconds must be finite and positive")
        if type(self.max_concurrency) is not int or self.max_concurrency <= 0:
            raise ValueConstraintError("client max_concurrency must be a positive integer")
