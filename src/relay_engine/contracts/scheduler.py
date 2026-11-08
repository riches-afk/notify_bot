from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Protocol

from relay_engine.domain.errors import ValueConstraintError

type PollOperation = Callable[[], Coroutine[None, None, None]]


@dataclass(frozen=True, slots=True)
class PollJob:
    source_id: str
    interval_seconds: int
    operation: PollOperation

    def __post_init__(self) -> None:
        if type(self.interval_seconds) is not int or self.interval_seconds <= 0:
            raise ValueConstraintError("poll interval must be a positive integer")


class PollingScheduler(Protocol):
    def add(self, job: PollJob) -> None: ...

    def start(self) -> None: ...

    def pause(self) -> None: ...

    async def wait_failure(self) -> None:
        """Raise SchedulerError when scheduling or a callback fails."""
        ...

    async def aclose(self) -> None:
        """Idempotently acknowledge SDK shutdown without draining owned operations."""
        ...
