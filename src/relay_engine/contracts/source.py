from collections.abc import AsyncIterator
from typing import Protocol

from relay_engine.domain.models import JsonValue, SourceBatch


class Source(Protocol):
    async def aclose(self) -> None: ...


class PollingSource(Source, Protocol):
    async def fetch(self, checkpoint: JsonValue) -> SourceBatch: ...


class StreamingSource(Source, Protocol):
    def stream(self, checkpoint: JsonValue) -> AsyncIterator[SourceBatch]: ...
