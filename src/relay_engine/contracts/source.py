from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from relay_engine.domain.models import JsonValue, SourceBatch


class Source(Protocol):
    async def aclose(self) -> None: ...


@runtime_checkable
class PollingSource(Source, Protocol):
    async def fetch(self, checkpoint: JsonValue) -> SourceBatch: ...


@runtime_checkable
class StreamingSource(Source, Protocol):
    def stream(self, checkpoint: JsonValue) -> AsyncIterator[SourceBatch]: ...
