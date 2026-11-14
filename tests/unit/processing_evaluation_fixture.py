from asyncio import CancelledError
from dataclasses import dataclass

from relay_engine.domain.models import Content, InboundMessage
from relay_engine.domain.routing_errors import RoutingError


@dataclass(frozen=True, slots=True)
class RaiseProcessing:
    error: RoutingError | CancelledError | RuntimeError

    async def process(self, message: InboundMessage) -> Content:
        raise self.error


class FalsyRoutingError(RoutingError):
    def __bool__(self) -> bool:
        return False

    def __str__(self) -> str:
        raise AssertionError("expected errors must not be rendered")
