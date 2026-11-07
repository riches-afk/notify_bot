from collections.abc import Callable
from typing import Annotated, Final, assert_never

import aiosqlite
from pydantic import Field, TypeAdapter, ValidationError

from relay_engine.domain.dlq import (
    DeadLetterSummary,
    DeliveryRequeueContext,
    RequeueContext,
    RequeueRequest,
    RequeueResult,
    RoutingRequeueContext,
)
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import RoutingSnapshot, StorageError
from relay_engine.domain.models import Content, DeliveryRequest, JsonValue
from relay_engine.infrastructure.sqlite_dlq_decode import (
    _DELIVERY_CAS,
    _DELIVERY_ORIGIN,
    _ROUTING_ORIGIN,
    _SNAPSHOT,
    _decode,
)
from relay_engine.infrastructure.sqlite_dlq_reader import _read_letter
from relay_engine.infrastructure.sqlite_readonly import _read_transaction
from relay_engine.infrastructure.sqlite_uow import _SqliteSession

_DESTINATION: Final = TypeAdapter(dict[str, JsonValue])
_CONTENT: Final = TypeAdapter(Annotated[Content, Field(discriminator="kind")])
_RESET_ROUTING: Final = """UPDATE incoming_events SET status = 'pending', route_attempts = 0,
    route_next_attempt_at_ms = ?, last_error_code = NULL, last_error_summary = NULL,
    routed_at_ms = NULL WHERE id = ? AND status = 'dead'"""
_RESET_DELIVERY: Final = """UPDATE deliveries SET status = 'pending', attempts = 0,
    next_attempt_at_ms = ?, lease_until_ms = NULL, claim_token = NULL, remote_message_id = NULL,
    last_error_code = NULL, last_error_summary = NULL, completed_at_ms = NULL, updated_at_ms = ?
    WHERE id = ? AND status = 'dead'"""


async def _snapshot(
    connection: aiosqlite.Connection, config_hash: str,
) -> RoutingSnapshot | None:
    async with connection.execute(
        "SELECT config_hash, rules_json FROM routing_snapshots WHERE config_hash = ?",
        (config_hash,),
    ) as cursor:
        row = await cursor.fetchone()
    return None if row is None else _decode(_SNAPSHOT, row)


async def _context(
    connection: aiosqlite.Connection, summary: DeadLetterSummary,
) -> RequeueContext | None:
    match summary.origin_kind:
        case "routing":
            async with connection.execute(
                """SELECT id AS origin_id, status AS origin_status,
                route_config_hash AS config_hash FROM incoming_events WHERE id = ?""",
                (summary.origin_id,),
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                return None
            origin = _decode(_ROUTING_ORIGIN, row)
            return RoutingRequeueContext(
                dead_letter_id=summary.id, dead_letter_state=summary.state,
                origin_id=origin.origin_id, origin_status=origin.origin_status,
                config_hash=origin.config_hash, snapshot=await _snapshot(connection,
                                                                         origin.config_hash),
            )
        case "delivery":
            async with connection.execute(
                """SELECT d.id AS origin_id, d.status AS origin_status,
                e.route_config_hash AS config_hash, d.client_id, d.event_id, d.route_id,
                d.target_id, d.destination_json, d.content_json FROM deliveries d
                JOIN incoming_events e ON e.id = d.event_id WHERE d.id = ?""", (summary.origin_id,),
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                return None
            delivery = _decode(_DELIVERY_ORIGIN, row)
            try:
                request = DeliveryRequest(
                    delivery_id=delivery.origin_id, event_id=delivery.event_id,
                    route_id=delivery.route_id, target_id=delivery.target_id,
                    destination=_DESTINATION.validate_json(delivery.destination_json, strict=True),
                    content=_CONTENT.validate_json(delivery.content_json, strict=True),
                )
            except (ValidationError, ValueConstraintError):
                raise StorageError("corrupt") from None
            return DeliveryRequeueContext(
                dead_letter_id=summary.id, dead_letter_state=summary.state,
                origin_id=delivery.origin_id, origin_status=delivery.origin_status,
                config_hash=delivery.config_hash,
                snapshot=await _snapshot(connection, delivery.config_hash),
                client_id=delivery.client_id, request=request,
            )
        case unreachable:
            assert_never(unreachable)


class _SqliteDlqAdministrator:
    def __init__(self, session: _SqliteSession, clock: Callable[[], int]) -> None:
        self._session = session
        self._clock = clock

    async def read_requeue_context(self, dead_letter_id: str) -> RequeueContext | None:
        async with _read_transaction(self._session) as connection:
            summary = await _read_letter(connection, dead_letter_id)
            return None if summary is None else await _context(connection, summary)

    async def requeue(self, request: RequeueRequest) -> RequeueResult:
        async with self._session.transaction() as connection:
            summary = await _read_letter(connection, request.dead_letter_id)
            if summary is None:
                return "not_found"
            match summary.state:
                case "requeued":
                    return "already_requeued"
                case "open":
                    return await self._requeue_open(connection, summary, request)
                case unreachable:
                    assert_never(unreachable)

    async def _requeue_open(
        self, connection: aiosqlite.Connection, summary: DeadLetterSummary, request: RequeueRequest,
    ) -> RequeueResult:
        if (summary.origin_kind, summary.origin_id) != (request.origin_kind, request.origin_id):
            return "conflict"
        match summary.origin_kind:
            case "routing":
                async with connection.execute(
                    """SELECT id AS origin_id, status AS origin_status,
                    route_config_hash AS config_hash FROM incoming_events WHERE id = ?""",
                    (summary.origin_id,),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    return "conflict"
                origin = _decode(_ROUTING_ORIGIN, row)
                if (origin.origin_status, origin.config_hash) != ("dead", request.config_hash):
                    return "conflict"
                now = self._clock()
                async with connection.execute(_RESET_ROUTING, (now, summary.origin_id)) as cursor:
                    changed = cursor.rowcount
            case "delivery":
                async with connection.execute(
                    """SELECT d.status AS origin_status, e.route_config_hash AS config_hash
                    FROM deliveries d JOIN incoming_events e ON e.id = d.event_id
                    WHERE d.id = ?""", (summary.origin_id,),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    return "conflict"
                delivery = _decode(_DELIVERY_CAS, row)
                if (delivery.origin_status, delivery.config_hash) != ("dead", request.config_hash):
                    return "conflict"
                now = self._clock()
                async with connection.execute(
                    _RESET_DELIVERY, (now, now, summary.origin_id),
                ) as cursor:
                    changed = cursor.rowcount
            case unreachable:
                assert_never(unreachable)
        if changed != 1:
            raise StorageError("integrity")
        async with connection.execute(
            """UPDATE dead_letters SET state = 'requeued', requeued_at_ms = ?,
            requeue_count = requeue_count + 1 WHERE id = ? AND state = 'open'""", (now, summary.id),
        ) as cursor:
            if cursor.rowcount != 1:
                raise StorageError("integrity")
        return "requeued"
