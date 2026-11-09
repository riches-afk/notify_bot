from typing import Literal, Protocol

from relay_engine.domain.operations import DatabaseSample, QueueItem


class OperationsReader(Protocol):
    async def probe(self) -> None: ...

    async def sample(self, now_ms: int) -> DatabaseSample: ...

    async def list_queue(
        self, *, limit: int = 50, status: Literal["pending", "sending", "retry"] | None = None,
    ) -> tuple[QueueItem, ...]: ...


class MaintenanceRepository(Protocol):
    async def retain(self, cutoff_ms: int, *, limit: int = 100) -> int:
        """Delete eligible complete event families; return the parent count, not SQL row count."""
        ...
