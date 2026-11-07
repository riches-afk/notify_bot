from dataclasses import dataclass
from datetime import UTC, datetime

from relay_engine.contracts.processing import Processor
from relay_engine.contracts.routing import CompiledRoute
from relay_engine.domain.models import Content, InboundMessage, JsonContent
from relay_engine.domain.routing import RoutePredicate, RoutingTarget
from relay_engine.domain.routing_errors import RoutingError


def inbound(content: Content) -> InboundMessage:
    return InboundMessage(
        id="event-1",
        source_id="source-1",
        dedup_key="external-1",
        occurred_at=datetime(2026, 1, 1, 1, 2, 3, tzinfo=UTC),
        received_at=datetime(2026, 1, 1, 1, 2, 4, tzinfo=UTC),
        content=content,
        attributes={"upstream": {"tags": ["original"]}},
        route_config_hash="a" * 64,
    )


def compiled_route(
    route_id: str,
    processors: tuple[Processor, ...] = (),
    targets: tuple[RoutingTarget, ...] = (),
) -> CompiledRoute:
    return CompiledRoute(route_id, ("source-1",), RoutePredicate(), processors, targets)


@dataclass(frozen=True, slots=True)
class RememberMessage:
    seen: list[InboundMessage]

    async def process(self, message: InboundMessage) -> Content:
        self.seen.append(message)
        return message.content


@dataclass(frozen=True, slots=True)
class MutateView:
    async def process(self, message: InboundMessage) -> Content:
        assert isinstance(message.content, JsonContent)
        payload = message.content.value
        assert isinstance(payload, dict)
        nested = payload["nested"]
        assert isinstance(nested, dict)
        tags = nested["tags"]
        assert isinstance(tags, list)
        tags.append("mutated")
        upstream = message.attributes["upstream"]
        assert isinstance(upstream, dict)
        upstream_tags = upstream["tags"]
        assert isinstance(upstream_tags, list)
        upstream_tags.append("mutated")
        for field in ("id", "source_id", "dedup_key", "route_config_hash"):
            object.__setattr__(message, field, "mutated")
        object.__setattr__(message, "schema_version", 99)
        object.__setattr__(message, "occurred_at", None)
        object.__setattr__(message, "received_at", datetime(2000, 1, 1, tzinfo=UTC))
        return JsonContent(value={"step": "returned"})


@dataclass(frozen=True, slots=True)
class FailRouting:
    async def process(self, message: InboundMessage) -> Content:
        raise RoutingError("processor_failed")
