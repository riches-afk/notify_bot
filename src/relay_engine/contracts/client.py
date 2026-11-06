from typing import Protocol

from relay_engine.domain.models import ClientCapabilities, DeliveryRequest, SendResult


class Client(Protocol):
    @property
    def capabilities(self) -> ClientCapabilities: ...

    async def send(self, request: DeliveryRequest) -> SendResult: ...

    async def aclose(self) -> None: ...
