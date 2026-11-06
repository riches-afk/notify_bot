from relay_engine.infrastructure.config_schema import (
    RelayConfig,
    RouteConfig,
    StrictModel,
    TargetConfig,
)


class RoutingSourceIdentity(StrictModel):
    id: str


class RoutingClientIdentity(StrictModel):
    id: str
    plugin: str


class RoutingSnapshotPayload(StrictModel):
    sources: tuple[RoutingSourceIdentity, ...]
    clients: tuple[RoutingClientIdentity, ...]
    targets: tuple[TargetConfig, ...]
    routes: tuple[RouteConfig, ...]


def routing_snapshot_payload(config: RelayConfig) -> RoutingSnapshotPayload:
    return RoutingSnapshotPayload(
        sources=tuple(RoutingSourceIdentity(id=source.id) for source in config.sources),
        clients=tuple(
            RoutingClientIdentity(id=client.id, plugin=client.plugin) for client in config.clients
        ),
        targets=config.targets,
        routes=config.routes,
    )
