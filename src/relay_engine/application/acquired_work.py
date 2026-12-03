from collections.abc import Callable, Coroutine
from dataclasses import dataclass

from relay_engine.domain.models import JsonValue, SourceBatch


@dataclass(frozen=True, slots=True)
class AcquiredWork:
    original_batch: SourceBatch
    complete: Callable[[], Coroutine[None, None, SourceBatch]] | None = None


@dataclass(frozen=True, slots=True)
class DeferredWork:
    observed_event_count: int
    complete: Callable[[], Coroutine[None, None, SourceBatch]]


type Acquire = Callable[[JsonValue], Coroutine[None, None, AcquiredWork | DeferredWork]]
