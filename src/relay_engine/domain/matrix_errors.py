from dataclasses import dataclass
from math import isfinite
from typing import Literal

from relay_engine.domain.errors import SendErrorCategory, ValueConstraintError

type EditErrorCode = Literal[
    'document', 'registration', 'binding', 'unsafe_yaml', 'conflict', 'filesystem', 'publication',
]


@dataclass(slots=True)
class MatrixYamlError(Exception):
    """Safe boundary failure; published means replacement happened but durability is uncertain."""

    code: EditErrorCode
    published: bool = False

    def __str__(self) -> str:
        return f'managed Matrix YAML operation failed ({self.code})'


@dataclass(slots=True)
class MatrixOnboardingTerminalError(Exception):
    reason: Literal["terminal", "busy", "input", "output", "target"]

    def __str__(self) -> str:
        return f"Matrix onboarding terminal failed: {self.reason}"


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
