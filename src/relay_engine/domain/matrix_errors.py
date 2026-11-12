from dataclasses import dataclass
from math import isfinite

from relay_engine.domain.errors import SendErrorCategory, ValueConstraintError


@dataclass(slots=True)
class MatrixSessionError(Exception):
    category: SendErrorCategory
    retry_after_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.retry_after_seconds is not None and (
            not isfinite(self.retry_after_seconds) or self.retry_after_seconds < 0
        ):
            raise ValueConstraintError("Matrix Retry-After must be finite and nonnegative")
        Exception.__init__(self, self.category, self.retry_after_seconds)

    def __str__(self) -> str:
        return f"Matrix session failed: {self.category}"
