from relay_engine.contracts.routing import CompiledRoutingConfig
from relay_engine.domain.models import DeliveryIntent, InboundMessage
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.processing.pipeline import run_pipeline
from relay_engine.processing.rules import matches_route


class PureRouter:
    async def route(
        self, message: InboundMessage, routing_config: CompiledRoutingConfig
    ) -> tuple[DeliveryIntent, ...]:
        if routing_config.config_hash != message.route_config_hash:
            raise RoutingError("snapshot_incompatible")
        original = message.model_copy(deep=True)
        intents: list[DeliveryIntent] = []
        for route in routing_config.routes:
            if original.source_id not in route.source_ids:
                continue
            if not matches_route(original.content, route.predicate):
                continue
            content = await run_pipeline(original, route.processors)
            if content is None:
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
        return tuple(intents)
