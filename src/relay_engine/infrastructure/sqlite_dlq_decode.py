import json
import sqlite3
from dataclasses import dataclass
from typing import Annotated, Final

from pydantic import Field, TypeAdapter, ValidationError

from relay_engine.domain.dlq import (
    DeadLetterSummary,
    DeliveryAttemptView,
    DeliveryOriginStatus,
    RoutingOriginStatus,
)
from relay_engine.domain.inbox import RoutingSnapshot, StorageError


def _decode[T](adapter: TypeAdapter[T], row: sqlite3.Row) -> T:
    try:
        encoded = json.dumps(dict(row), allow_nan=False)
        return adapter.validate_json(encoded, strict=True)
    except (ValidationError, TypeError, ValueError):
        raise StorageError("corrupt") from None


@dataclass(frozen=True, slots=True)
class _RoutingOrigin:
    origin_id: Annotated[str, Field(min_length=1)]
    origin_status: RoutingOriginStatus
    config_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


@dataclass(frozen=True, slots=True)
class _DeliveryOrigin:
    origin_id: Annotated[str, Field(min_length=1)]
    origin_status: DeliveryOriginStatus
    config_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    client_id: Annotated[str, Field(min_length=1)]
    event_id: str
    route_id: str
    target_id: str
    destination_json: str
    content_json: str


@dataclass(frozen=True, slots=True)
class _RoutingDetail:
    status: RoutingOriginStatus
    route_attempts: Annotated[int, Field(ge=0)]


@dataclass(frozen=True, slots=True)
class _DeliveryDetail:
    status: DeliveryOriginStatus


@dataclass(frozen=True, slots=True)
class _DeliveryCas:
    origin_status: DeliveryOriginStatus
    config_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


_SUMMARY: Final = TypeAdapter(DeadLetterSummary)
_ATTEMPT: Final = TypeAdapter(DeliveryAttemptView)
_ROUTING_ORIGIN: Final = TypeAdapter(_RoutingOrigin)
_DELIVERY_ORIGIN: Final = TypeAdapter(_DeliveryOrigin)
_ROUTING_DETAIL: Final = TypeAdapter(_RoutingDetail)
_DELIVERY_DETAIL: Final = TypeAdapter(_DeliveryDetail)
_DELIVERY_CAS: Final = TypeAdapter(_DeliveryCas)
_SNAPSHOT: Final = TypeAdapter(RoutingSnapshot)
_SUMMARY_COLUMNS: Final = (
    "id, origin_kind, origin_id, reason_code, created_at_ms, requeued_at_ms, requeue_count, state"
)
