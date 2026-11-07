from dataclasses import dataclass

from relay_engine.contracts.processing import Processor
from relay_engine.domain.routing import RoutePredicate, RoutingTarget


@dataclass(frozen=True, slots=True)
class CompiledRoute:
    id: str
    source_ids: tuple[str, ...]
    predicate: RoutePredicate
    processors: tuple[Processor, ...]
    targets: tuple[RoutingTarget, ...]


@dataclass(frozen=True, slots=True)
class CompiledRoutingConfig:
    config_hash: str
    routes: tuple[CompiledRoute, ...]
