import json
from datetime import UTC, datetime
from hashlib import sha256

from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import Content, InboundMessage
from relay_engine.infrastructure.routing_snapshot import RoutingSnapshotPayload
from tests.unit.phase2_snapshot_fixture import PHASE2_CONFIG_HASH, PHASE2_RULES_JSON


def historic_snapshot() -> RoutingSnapshot:
    return RoutingSnapshot(PHASE2_CONFIG_HASH, PHASE2_RULES_JSON)


def historic_payload() -> RoutingSnapshotPayload:
    return RoutingSnapshotPayload.model_validate_json(PHASE2_RULES_JSON)


def snapshot_from(payload: RoutingSnapshotPayload) -> RoutingSnapshot:
    encoded = json.dumps(
        payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    )
    return RoutingSnapshot(sha256(encoded.encode()).hexdigest(), encoded)


def message(content: Content, snapshot: RoutingSnapshot | None = None) -> InboundMessage:
    return InboundMessage(
        id="event", source_id="feed", dedup_key="external", occurred_at=None,
        received_at=datetime(2026, 1, 1, tzinfo=UTC), content=content, attributes={},
        route_config_hash=(snapshot or historic_snapshot()).config_hash,
    )
