from typing import Protocol, runtime_checkable

from relay_engine.domain.client_options import ClientExecutionPolicy
from relay_engine.domain.models import ClientCapabilities, DeliveryRequest, JsonValue, SendResult


@runtime_checkable
class Client(Protocol):
    """One-target sends with no internal retry or scheduling implementation dependencies.

    Cancellation is best effort: retain execution capacity and attempt tracking
    until the physical blocking future ends, including during close/drain.
    Cancellation during shutdown must propagate, not become an ordinary failure.
    """

    @property
    def capabilities(self) -> ClientCapabilities: ...

    @property
    def execution_policy(self) -> ClientExecutionPolicy: ...

    async def validate_destination(self, destination: dict[str, JsonValue]) -> None:
        """Validate local destination semantics without network access."""
        ...

    async def send(self, request: DeliveryRequest) -> SendResult: ...

    async def aclose(self) -> None: ...
