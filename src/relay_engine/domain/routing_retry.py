from dataclasses import dataclass
from math import floor

from relay_engine.domain.errors import ValueConstraintError


@dataclass(frozen=True, slots=True)
class RoutingRetryPolicy:
    max_attempts: int = 3
    base_delay_seconds: int = 2
    max_delay_seconds: int = 3600

    def __post_init__(self) -> None:
        if self.max_attempts <= 0:
            raise ValueConstraintError("routing max_attempts must be positive")
        if self.base_delay_seconds <= 0 or self.max_delay_seconds <= 0:
            raise ValueConstraintError("routing retry delays must be positive")
        if self.max_delay_seconds < self.base_delay_seconds:
            raise ValueConstraintError("max_delay_seconds must be at least base_delay_seconds")

    def delay_ms(self, failure_count: int, jitter: float) -> int:
        if failure_count < 1:
            raise ValueConstraintError("routing failure_count must be at least one")
        if not 0.8 <= jitter <= 1.2:
            raise ValueConstraintError("routing jitter must be between 0.8 and 1.2")
        delay_seconds = self.base_delay_seconds
        remaining_doublings = failure_count - 1
        while remaining_doublings and delay_seconds < self.max_delay_seconds:
            delay_seconds = min(self.max_delay_seconds, delay_seconds * 2)
            remaining_doublings -= 1
        return floor(1000 * delay_seconds * jitter)
