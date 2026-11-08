from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from relay_engine.domain.models import SourceBatch
from relay_engine.domain.polling import SourceErrorCode
from relay_engine.domain.streaming import StreamPolicy


@runtime_checkable
class ClosableSourceIterator(Protocol):
    def __aiter__(self) -> "ClosableSourceIterator": ...

    async def __anext__(self) -> SourceBatch: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class StreamingPolicyProvider(Protocol):
    @property
    def streaming_policy(self) -> StreamPolicy: ...


@dataclass(frozen=True, slots=True)
class StreamReport:
    source_id: str
    code: Literal[
        "stream_ok", "stream_failed", "stream_ended", "frame_rejected", "reconnect_scheduled",
        "backlog_soft", "backlog_hard", "backlog_resumed", "gap_risk",
    ]
    reason: SourceErrorCode | Literal["disconnect", "backpressure", "shutdown"] | None = None
    backlog: int | None = None
    delay_seconds: float | None = None


class StreamReporter(Protocol):
    def emit(self, report: StreamReport) -> None:
        """Report synchronously without blocking the caller."""
        ...
