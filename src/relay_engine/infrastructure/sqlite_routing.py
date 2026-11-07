from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from random import uniform
from typing import Final, Literal, assert_never
from uuid import uuid4

import aiosqlite

from relay_engine.contracts.repository import InboxRepository
from relay_engine.domain.inbox import DedupPolicy, RoutingSnapshot, StorageError
from relay_engine.domain.models import DeliveryIntent
from relay_engine.domain.routing_errors import RoutingFailure
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.routing_preparation import _failure_summary, _prepare_intents
from relay_engine.infrastructure.sqlite_inbox import (
    SqliteSettings,
    _now_ms,
    _open_inbox_session,
    _SqliteInbox,
)
from relay_engine.infrastructure.sqlite_uow import _SqliteSession

_INSERT_DELIVERY: Final = """INSERT INTO deliveries (
    id, event_id, route_id, target_id, client_id, destination_json, content_json,
    status, attempts, next_attempt_at_ms, created_at_ms, updated_at_ms
) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)
ON CONFLICT(event_id, route_id, target_id) DO NOTHING"""


async def _pending_attempts(connection: aiosqlite.Connection, event_id: str) -> int | None:
    async with connection.execute(
        "SELECT status, route_attempts FROM incoming_events WHERE id = ?", (event_id,)
    ) as cursor:
        row = await cursor.fetchone()
    if row is None:
        raise StorageError("integrity")
    status: Literal["pending", "routed", "dead"] = row[0]
    attempts: int = row[1]
    match status:
        case "pending":
            return attempts
        case "routed" | "dead":
            return None
        case unreachable:
            assert_never(unreachable)


def _jitter() -> float:
    return uniform(0.8, 1.2)


class _SqliteRoutingInbox(_SqliteInbox):
    def __init__(
        self, session: _SqliteSession, settings: SqliteSettings, clock: Callable[[], int],
        *, retry_policy: RoutingRetryPolicy, jitter: Callable[[], float],
    ) -> None:
        super().__init__(session, settings, clock)
        self._retry_policy = retry_policy
        self._jitter = jitter

    async def read_snapshot_for_routing(self, config_hash: str) -> RoutingSnapshot | None:
        return await self._read_snapshot(config_hash)

    async def complete_routing(self, event_id: str, intents: tuple[DeliveryIntent, ...]) -> None:
        prepared = _prepare_intents(intents)
        async with self._session.transaction() as connection:
            if await _pending_attempts(connection, event_id) is None:
                return
            now = self._clock()
            for intent in prepared:
                async with connection.execute(
                    _INSERT_DELIVERY, (str(uuid4()), event_id, *intent, now, now, now)
                ):
                    pass
            async with connection.execute(
                "UPDATE incoming_events SET status = 'routed', routed_at_ms = ? WHERE id = ?",
                (now, event_id),
            ):
                pass

    async def fail_routing(self, event_id: str, failure: RoutingFailure) -> None:
        summary = _failure_summary(failure.code)
        async with self._session.transaction() as connection:
            previous_attempts = await _pending_attempts(connection, event_id)
            if previous_attempts is None:
                return
            attempts = previous_attempts + 1
            now = self._clock()
            if attempts < self._retry_policy.max_attempts:
                due = now + self._retry_policy.delay_ms(attempts, self._jitter())
                async with connection.execute(
                    """UPDATE incoming_events SET route_attempts = ?,
                    route_next_attempt_at_ms = ?, last_error_code = ?, last_error_summary = ?
                    WHERE id = ?""", (attempts, due, failure.code, summary, event_id),
                ):
                    pass
                return
            async with connection.execute(
                """UPDATE incoming_events SET status = 'dead', route_attempts = ?,
                last_error_code = ?, last_error_summary = ? WHERE id = ?""",
                (attempts, failure.code, summary, event_id),
            ):
                pass
            async with connection.execute(
                """INSERT INTO dead_letters (
                id, origin_kind, origin_id, reason_code, error_summary, created_at_ms, state
                ) VALUES (?, 'routing', ?, ?, ?, ?, 'open')""",
                (str(uuid4()), event_id, failure.code, summary, now),
            ):
                pass


@asynccontextmanager
async def open_routing_inbox(
    settings: SqliteSettings, *, retry_policy: RoutingRetryPolicy,
    clock: Callable[[], int] = _now_ms, jitter: Callable[[], float] = _jitter,
) -> AsyncIterator[InboxRepository[DedupPolicy]]:
    async with _open_inbox_session(settings, clock) as session:
        yield _SqliteRoutingInbox(session, settings, clock,
                                  retry_policy=retry_policy, jitter=jitter)
