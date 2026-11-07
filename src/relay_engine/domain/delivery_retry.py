from dataclasses import dataclass
from math import floor, isfinite

from relay_engine.domain.errors import ValueConstraintError


@dataclass(frozen=True, slots=True)
class DeliveryRetryPolicy:
    max_attempts: int = 6
    base_delay_seconds: int = 2
    max_delay_seconds: int = 3600

    def __post_init__(self) -> None:
        if self.max_attempts <= 0:
            raise ValueConstraintError("delivery max_attempts must be positive")
        if self.base_delay_seconds <= 0 or self.max_delay_seconds <= 0:
            raise ValueConstraintError("delivery retry delays must be positive")
        if self.max_delay_seconds < self.base_delay_seconds:
            raise ValueConstraintError("max_delay_seconds must be at least base_delay_seconds")

    def delay_ms(
        self, cycle_attempt_no: int, jitter: float, *, retry_after_seconds: float | None = None,
    ) -> int:
        if cycle_attempt_no < 1:
            raise ValueConstraintError("delivery cycle_attempt_no must be at least one")
        if not 0.8 <= jitter <= 1.2:
            raise ValueConstraintError("delivery jitter must be between 0.8 and 1.2")
        if retry_after_seconds is not None:
            if not isfinite(retry_after_seconds) or retry_after_seconds < 0:
                raise ValueConstraintError("delivery Retry-After must be finite and nonnegative")
            return floor(1000 * min(self.max_delay_seconds, retry_after_seconds))
        delay_seconds = self.base_delay_seconds
        remaining_doublings = cycle_attempt_no - 1
        while remaining_doublings and delay_seconds < self.max_delay_seconds:
            delay_seconds = min(self.max_delay_seconds, delay_seconds * 2)
            remaining_doublings -= 1
        return floor(1000 * delay_seconds * jitter)
