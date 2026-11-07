from typing import Protocol, runtime_checkable

from relay_engine.domain.models import Content, DeliveryIntent, InboundMessage


@runtime_checkable
class Processor(Protocol):
    async def process(self, message: InboundMessage) -> Content | None: ...


class Router[RoutingConfig](Protocol):
    async def route(
        self, message: InboundMessage, routing_config: RoutingConfig
    ) -> tuple[DeliveryIntent, ...]: ...
