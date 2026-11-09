from typing import Protocol

from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.runtime_status import (
    ProcessIdentity,
    RepositoryOutcome,
    RuntimeSnapshot,
    TelemetrySample,
)


class OutcomeObserver(Protocol):
    def emit(self, outcome: RepositoryOutcome) -> None:
        """Observe a normally acknowledged operation synchronously without I/O."""
        ...


class RuntimeTelemetry(Protocol):
    def emit(self, report: PollingReport | StreamReport | RepositoryOutcome) -> None:
        """Update bounded process-local observations synchronously without I/O."""
        ...

    def sample(self, now_ms: int) -> TelemetrySample: ...


class RuntimePublisher(Protocol):
    @property
    def identity(self) -> ProcessIdentity: ...

    @property
    def run_id(self) -> str: ...

    async def publish(self, snapshot: RuntimeSnapshot) -> None: ...
