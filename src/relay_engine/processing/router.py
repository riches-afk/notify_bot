from typing import assert_never

from relay_engine.contracts.routing import CompiledRoutingConfig
from relay_engine.domain.models import DeliveryIntent, InboundMessage
from relay_engine.domain.processing_evaluation import (
    RoutingEvaluation,
    RoutingFailed,
    RoutingReturned,
)
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.processing._trace import TraceBuffer
from relay_engine.processing.pipeline import _run_pipeline
from relay_engine.processing.rules import matches_route


class PureRouter:
    async def route(
        self, message: InboundMessage, routing_config: CompiledRoutingConfig
    ) -> tuple[DeliveryIntent, ...]:
        match await self.evaluate(message, routing_config):
            case RoutingReturned(intents=intents):
                return intents
            case RoutingFailed(error=error):
                raise error
            case unreachable:
                assert_never(unreachable)

    async def evaluate(
        self, message: InboundMessage, routing_config: CompiledRoutingConfig,
        *, trace_limit: int = 0,
    ) -> RoutingEvaluation:
        trace = TraceBuffer(trace_limit) if trace_limit > 0 else None
        try:
            intents = await _route(message, routing_config, trace)
        except RoutingError as error:
            return RoutingFailed(error, trace.snapshot() if trace is not None else None)
        return RoutingReturned(intents, trace.snapshot() if trace is not None else None)


async def _route(
    message: InboundMessage, routing_config: CompiledRoutingConfig, trace: TraceBuffer | None,
) -> tuple[DeliveryIntent, ...]:
    if routing_config.config_hash != message.route_config_hash:
        raise RoutingError("snapshot_incompatible")
    original = message.model_copy(deep=True)
    intents: list[DeliveryIntent] = []
    for route in routing_config.routes:
        if trace is not None:
            trace.select_route(route.id)
        if original.source_id not in route.source_ids:
            if trace is not None:
                trace.route("source_skip")
            continue
        if not matches_route(original.content, route.predicate):
            if trace is not None:
                trace.route("predicate_skip")
            continue
        try:
            content = await _run_pipeline(original, route.processors, trace)
            if content is None:
                if trace is not None:
                    trace.route("drop")
                continue
            for target in route.targets:
                if content.kind not in target.accepted_content_kinds:
                    raise RoutingError("plugin_incompatible")
            for target in route.targets:
                intents.append(DeliveryIntent(
                    route_id=route.id,
                    target_id=target.id,
                    client_id=target.client_id,
                    destination=target.destination,
                    content=content.model_copy(deep=True),
                ))
        except RoutingError as error:
            if trace is not None:
                trace.route("error", error_code=error.code)
            raise
        if trace is not None:
            trace.route("fanout", intent_count=len(route.targets))
    return tuple(intents)
