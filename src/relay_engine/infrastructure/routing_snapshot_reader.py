from pydantic import ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.inbox_preparation import _prepare_snapshot
from relay_engine.infrastructure.routing_snapshot import RoutingSnapshotPayload


def decode_routing_snapshot(snapshot: RoutingSnapshot) -> RoutingSnapshotPayload:
    try:
        prepared = _prepare_snapshot(snapshot)
    except ValueConstraintError:
        raise RoutingError("snapshot_incompatible") from None
    try:
        payload = RoutingSnapshotPayload.model_validate_json(prepared.rules_json)
    except ValidationError:
        raise RoutingError("snapshot_incompatible") from None
    source_ids = _identifiers(tuple(source.id for source in payload.sources))
    client_ids = _identifiers(tuple(client.id for client in payload.clients))
    target_ids = _identifiers(tuple(target.id for target in payload.targets))
    _identifiers(tuple(route.id for route in payload.routes))
    for target in payload.targets:
        if target.client_id not in client_ids:
            raise RoutingError("snapshot_incompatible")
    for route in payload.routes:
        sources = _identifiers(route.source_ids)
        targets = _identifiers(route.target_ids)
        if not sources <= source_ids or not targets <= target_ids:
            raise RoutingError("snapshot_incompatible")
        if route.when.json_field is not None and route.when.content_kind == "text":
            raise RoutingError("snapshot_incompatible")
    return payload


def _identifiers(values: tuple[str, ...]) -> set[str]:
    identifiers = set(values)
    if len(identifiers) != len(values) or any(not value.strip() for value in values):
        raise RoutingError("snapshot_incompatible")
    return identifiers
