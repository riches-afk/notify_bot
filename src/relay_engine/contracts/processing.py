from typing import Protocol

from relay_engine.domain.models import Content, DeliveryIntent, InboundMessage


class Processor(Protocol):
    async def process(self, message: InboundMessage) -> Content | None: ...


class Router[RoutingConfig](Protocol):
    async def route(
        self, message: InboundMessage, routing_config: RoutingConfig
    ) -> tuple[DeliveryIntent, ...]: ...
