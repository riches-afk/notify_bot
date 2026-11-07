from collections.abc import Sequence
from typing import NamedTuple
from uuid import uuid4

import aiosqlite

from relay_engine.domain.delivery_errors import DeliveryErrorCode, delivery_error_summary
from relay_engine.domain.dlq import DeliveryAttemptOutcome
from relay_engine.domain.inbox import StorageError


class _ClaimKey(NamedTuple):
    delivery_id: str
    token: str


async def _execute(
    connection: aiosqlite.Connection, sql: str, parameters: Sequence[str | int | None] = (),
) -> int:
    async with connection.execute(sql, parameters) as cursor:
        return cursor.rowcount


async def _current_cycle(connection: aiosqlite.Connection, key: _ClaimKey) -> int | None:
    async with connection.execute(
        """SELECT attempts FROM deliveries
        WHERE id = ? AND status = 'sending' AND claim_token = ?""", key,
    ) as cursor:
        row = await cursor.fetchone()
    if row is None:
        return None
    attempts: int = row[0]
    return attempts


async def _finish_attempt(
    connection: aiosqlite.Connection, key: _ClaimKey, outcome: DeliveryAttemptOutcome,
    now: int, code: DeliveryErrorCode | None = None,
) -> None:
    changed = await _execute(connection, """UPDATE delivery_attempts
        SET outcome = ?, finished_at_ms = ?, error_code = ?, error_summary = ?
        WHERE delivery_id = ? AND claim_token = ? AND outcome = 'started'""",
        (outcome, now, code, None if code is None else delivery_error_summary(code), *key))
    if changed != 1:
        raise StorageError("integrity")


async def _dead_letter(
    connection: aiosqlite.Connection, delivery_id: str, code: DeliveryErrorCode, now: int,
) -> None:
    await _execute(connection, """INSERT INTO dead_letters
        (id, origin_kind, origin_id, reason_code, error_summary, created_at_ms, state)
        VALUES (?, 'delivery', ?, ?, ?, ?, 'open')""",
        (str(uuid4()), delivery_id, code, delivery_error_summary(code), now))


async def _kill_delivery(
    connection: aiosqlite.Connection, delivery_id: str, code: DeliveryErrorCode, now: int,
) -> None:
    await _execute(connection, """UPDATE deliveries SET status = 'dead', claim_token = NULL,
        lease_until_ms = NULL, last_error_code = ?, last_error_summary = ?,
        completed_at_ms = ?, updated_at_ms = ? WHERE id = ?""",
        (code, delivery_error_summary(code), now, now, delivery_id))
    await _dead_letter(connection, delivery_id, code, now)
