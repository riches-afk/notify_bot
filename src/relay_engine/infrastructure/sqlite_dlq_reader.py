from typing import assert_never

import aiosqlite

from relay_engine.domain.dlq import DeadLetterDetail, DeadLetterSummary
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.sqlite_dlq_decode import (
    _ATTEMPT,
    _DELIVERY_DETAIL,
    _ROUTING_DETAIL,
    _SUMMARY,
    _SUMMARY_COLUMNS,
    _decode,
)
from relay_engine.infrastructure.sqlite_readonly import _read_transaction
from relay_engine.infrastructure.sqlite_uow import _SqliteSession


async def _read_letter(
    connection: aiosqlite.Connection, dead_letter_id: str,
) -> DeadLetterSummary | None:
    async with connection.execute(
        f"SELECT {_SUMMARY_COLUMNS} FROM dead_letters WHERE id = ?", (dead_letter_id,),
    ) as cursor:
        row = await cursor.fetchone()
    return None if row is None else _decode(_SUMMARY, row)


class _SqliteDlqReader:
    def __init__(self, session: _SqliteSession) -> None:
        self._session = session

    async def list_dead_letters(self, *, limit: int) -> tuple[DeadLetterSummary, ...]:
        if not 1 <= limit <= 1000:
            raise ValueConstraintError("dead-letter limit must be between 1 and 1000")
        async with self._session.read() as connection, connection.execute(
            f"SELECT {_SUMMARY_COLUMNS} FROM dead_letters "
            "ORDER BY created_at_ms DESC, id DESC LIMIT ?",
            (limit,),
        ) as cursor:
            return tuple(_decode(_SUMMARY, row) for row in await cursor.fetchall())

    async def show_dead_letter(self, dead_letter_id: str) -> DeadLetterDetail | None:
        async with _read_transaction(self._session) as connection:
            summary = await _read_letter(connection, dead_letter_id)
            if summary is None:
                return None
            match summary.origin_kind:
                case "routing":
                    async with connection.execute(
                        "SELECT status, route_attempts FROM incoming_events WHERE id = ?",
                        (summary.origin_id,),
                    ) as cursor:
                        row = await cursor.fetchone()
                    origin = None if row is None else _decode(_ROUTING_DETAIL, row)
                    return DeadLetterDetail(
                        summary, None if origin is None else origin.status,
                        None if origin is None else origin.route_attempts, (), 0,
                    )
                case "delivery":
                    async with connection.execute(
                        "SELECT status FROM deliveries WHERE id = ?", (summary.origin_id,),
                    ) as cursor:
                        row = await cursor.fetchone()
                    delivery = None if row is None else _decode(_DELIVERY_DETAIL, row)
                    async with connection.execute(
                        """SELECT attempt_no, started_at_ms, finished_at_ms, outcome, error_code
                        FROM delivery_attempts WHERE delivery_id = ?
                        ORDER BY attempt_no DESC LIMIT 100""", (summary.origin_id,),
                    ) as cursor:
                        attempts = tuple(_decode(_ATTEMPT, row) for row in await cursor.fetchall())
                    async with connection.execute(
                        "SELECT count(*) FROM delivery_attempts WHERE delivery_id = ?",
                        (summary.origin_id,),
                    ) as cursor:
                        count = await cursor.fetchone()
                    assert count is not None
                    total: int = count[0]
                    return DeadLetterDetail(
                        summary, None if delivery is None else delivery.status,
                        None, attempts, total,
                    )
                case unreachable:
                    assert_never(unreachable)
