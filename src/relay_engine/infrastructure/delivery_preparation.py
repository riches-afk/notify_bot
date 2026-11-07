from sqlite3 import Row
from typing import Annotated, Final, NamedTuple

from pydantic import Field, TypeAdapter, ValidationError

from relay_engine.domain.delivery_errors import DELIVERY_ERROR_SUMMARIES
from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import Content, DeliveryRequest, JsonValue
from relay_engine.domain.repository import DeliveryCandidate

_SELECT_DELIVERY: Final = """SELECT d.id, d.event_id, d.route_id, d.target_id,
    d.destination_json, d.content_json, d.client_id, e.route_config_hash,
    d.attempts, d.claim_token FROM deliveries AS d
    JOIN incoming_events AS e ON e.id = d.event_id"""
_DUE_ORDER: Final = " ORDER BY d.next_attempt_at_ms, d.created_at_ms, d.id LIMIT ?"


class _DeliveryRow(NamedTuple):
    delivery_id: str
    event_id: str
    route_id: str
    target_id: str
    destination_json: str
    content_json: str
    client_id: Annotated[str, Field(min_length=1)]
    config_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    attempts: Annotated[int, Field(ge=0)]
    claim_token: str | None


class _DeliveryRecord(NamedTuple):
    candidate: DeliveryCandidate
    attempts: int
    claim_token: str | None


_ROW: Final = TypeAdapter[_DeliveryRow](_DeliveryRow)
_DESTINATION: Final = TypeAdapter[dict[str, JsonValue]](dict[str, JsonValue])
_CONTENT: Final = TypeAdapter[Content](Annotated[Content, Field(discriminator="kind")])


def _decode_delivery(values: Row) -> _DeliveryRecord:
    try:
        row = _ROW.validate_python(tuple(values), strict=True)
        request = DeliveryRequest(
            delivery_id=row.delivery_id, event_id=row.event_id,
            route_id=row.route_id, target_id=row.target_id,
            destination=_DESTINATION.validate_json(row.destination_json, strict=True),
            content=_CONTENT.validate_json(row.content_json, strict=True),
        )
    except (ValidationError, ValueError):
        raise StorageError("corrupt") from None
    return _DeliveryRecord(DeliveryCandidate(request, row.client_id, row.config_hash),
                           row.attempts, row.claim_token)


def _prepare_error(error: SendError) -> SendError:
    if error.code not in DELIVERY_ERROR_SUMMARIES:
        raise ValueConstraintError("invalid delivery error code")
    return SendError(error.category, error.retry_after_seconds, code=error.code)


def _exclude(column: str, identities: tuple[str, ...]) -> str:
    if not identities:
        return ""
    return f" AND {column} NOT IN ({','.join('?' for _ in identities)})"
