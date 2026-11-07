from typing import assert_never

from relay_engine.contracts.processing import Processor
from relay_engine.contracts.routing import CompiledRoute, CompiledRoutingConfig
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import ContentKind
from relay_engine.domain.routing import (
    EqualsCondition,
    ExistsCondition,
    InCondition,
    JsonPredicate,
    RoutePredicate,
    RoutingTarget,
)
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.config_schema import JsonFieldCondition, RouteConfig
from relay_engine.infrastructure.processor_instantiation import (
    client_capabilities,
    instantiate_processor,
)
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.routing_snapshot_reader import decode_routing_snapshot


class RoutingCompiler:
    def __init__(self, registry: Registry) -> None:
        self._registry = registry
        self._cache: dict[str, CompiledRoutingConfig] = {}

    def compile(self, snapshot: RoutingSnapshot) -> CompiledRoutingConfig:
        payload = decode_routing_snapshot(snapshot)
        cached = self._cache.get(snapshot.config_hash)
        if cached is not None:
            return cached
        clients = {
            client.id: client_capabilities(self._registry, client.plugin)
            for client in payload.clients
        }
        targets = {
            target.id: RoutingTarget(
                target.id, target.client_id,
                {key: value for key, value in target.destination.items()},
                clients[target.client_id].accepted_content_kinds,
            )
            for target in payload.targets
        }
        routes: list[CompiledRoute] = []
        for route in payload.routes:
            if not route.enabled:
                continue
            processors, kinds = self._processors(route)
            selected_targets = tuple(targets[target_id] for target_id in route.target_ids)
            for target in selected_targets:
                accepted = clients[target.client_id].accepted_content_kinds
                if kinds is not None and not kinds <= accepted:
                    raise RoutingError("plugin_incompatible")
            routes.append(CompiledRoute(
                route.id, route.source_ids,
                RoutePredicate(route.when.content_kind, _condition(route.when.json_field)),
                processors, selected_targets,
            ))
        compiled = CompiledRoutingConfig(snapshot.config_hash, tuple(routes))
        self._cache[snapshot.config_hash] = compiled
        return compiled

    def _processors(
        self, route: RouteConfig,
    ) -> tuple[tuple[Processor, ...], frozenset[ContentKind] | None]:
        kinds: frozenset[ContentKind] | None = None
        if route.when.content_kind is not None:
            kinds = frozenset({route.when.content_kind})
        if route.when.json_field is not None:
            kinds = frozenset({"json"})
        processors: list[Processor] = []
        for config in route.processors:
            processor, capabilities = instantiate_processor(self._registry, config)
            if kinds is not None and not kinds <= capabilities.input_content_kinds:
                raise RoutingError("plugin_incompatible")
            kinds = capabilities.output_content_kinds
            processors.append(processor)
        return tuple(processors), kinds


def _condition(condition: JsonFieldCondition | None) -> JsonPredicate | None:
    if condition is None:
        return None
    match condition.operator:
        case "exists":
            return ExistsCondition(condition.path)
        case "equals":
            return EqualsCondition(condition.path, condition.value)
        case "in":
            assert condition.values is not None
            return InCondition(condition.path, condition.values)
        case unreachable:
            assert_never(unreachable)
