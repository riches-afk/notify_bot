import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Final, NamedTuple, assert_never
from uuid import uuid4

from pydantic import ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import (
    ContentWindowDedup,
    DedupPolicy,
    ExternalIdDedup,
    RoutingSnapshot,
)
from relay_engine.domain.models import (
    InboundMessage,
    JsonContent,
    JsonValue,
    SourceBatch,
    SourceEvent,
)
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.routing_snapshot import RoutingSnapshotPayload
from relay_engine.infrastructure.sqlite_connection import SqliteSettings

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


def _json(value: JsonValue) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _milliseconds(value: datetime) -> int:
    delta = value - _EPOCH
    return delta.days * 86_400_000 + delta.seconds * 1000 + delta.microseconds // 1000


def _key(event: SourceEvent, policy: DedupPolicy, now_ms: int) -> str:
    match policy:
        case ExternalIdDedup():
            identifier = unicodedata.normalize("NFC", event.external_id or "").strip()
            if not identifier:
                raise ValueConstraintError("external_id dedup requires a nonempty stable ID")
            return identifier
        case ContentWindowDedup(window_seconds=seconds):
            content: dict[str, JsonValue] = event.content.model_dump(mode="json")
            digest = sha256(_json(content).encode("utf-8")).hexdigest()
            return f"content:{now_ms // (seconds * 1000)}:{digest}"
        case unreachable:
            assert_never(unreachable)


class _EventRow(NamedTuple):
    id: str
    source_id: str
    dedup_key: str
    external_id: str | None
    occurred_at_ms: int | None
    received_at_ms: int
    payload_json: str
    route_config_hash: str
    route_next_attempt_at_ms: int


@dataclass(frozen=True, slots=True)
class _PreparedBatch:
    events: tuple[_EventRow, ...]
    source_id: str
    checkpoint_json: str | None
    received_at_ms: int


def _prepare_batch(
    commit: BatchCommit[DedupPolicy], settings: SqliteSettings, now_ms: int
) -> _PreparedBatch:
    if not commit.source_id or re.fullmatch(r"[0-9a-f]{64}", commit.config_hash) is None:
        raise ValueConstraintError("invalid batch source or routing hash")
    try:
        batch = SourceBatch.model_validate(commit.batch.model_dump())
    except (ValidationError, ValueError):
        raise ValueConstraintError("invalid source batch") from None
    if len(batch.events) > settings.max_batch_events:
        raise ValueConstraintError("batch exceeds configured event limit")
    rows: list[_EventRow] = []
    for event in batch.events:
        if len(event.model_dump_json().encode("utf-8")) > settings.max_event_bytes:
            raise ValueConstraintError("event exceeds configured size limit")
        occurred_ms = None if event.occurred_at is None else _milliseconds(event.occurred_at)
        message = InboundMessage(
            id=str(uuid4()), source_id=commit.source_id,
            dedup_key=_key(event, commit.dedup_policy, now_ms),
            occurred_at=(
                None if occurred_ms is None else _EPOCH + timedelta(milliseconds=occurred_ms)
            ),
            received_at=_EPOCH + timedelta(milliseconds=now_ms), content=event.content,
            attributes=event.attributes, route_config_hash=commit.config_hash,
        )
        rows.append(_EventRow(
            message.id, message.source_id, message.dedup_key, event.external_id, occurred_ms,
            now_ms, message.model_dump_json(), message.route_config_hash, now_ms,
        ))
    checkpoint = _json(batch.checkpoint) if batch.has_checkpoint else None
    return _PreparedBatch(tuple(rows), commit.source_id, checkpoint, now_ms)


def _prepare_snapshot(snapshot: RoutingSnapshot) -> RoutingSnapshot:
    try:
        payload = RoutingSnapshotPayload.model_validate_json(snapshot.rules_json)
        document: dict[str, JsonValue] = payload.model_dump(mode="json")
        rules_json = _json(JsonContent(value=document).value)
    except (ValidationError, ValueError):
        raise ValueConstraintError("invalid sanitized routing snapshot") from None
    if sha256(rules_json.encode("utf-8")).hexdigest() != snapshot.config_hash:
        raise ValueConstraintError("routing snapshot hash does not match canonical rules")
    return RoutingSnapshot(snapshot.config_hash, rules_json)
