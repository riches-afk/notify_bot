from typing import Final

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_uow import _SqliteSession

_IDENTITIES: Final = TypeAdapter(tuple[str, ...])
_CANDIDATES: Final = """WITH protected(event_id) AS MATERIALIZED (
    SELECT origin_id FROM dead_letters INDEXED BY ix_dead_letters_state
        WHERE state='open' AND origin_kind='routing'
    UNION
    SELECT d.event_id FROM dead_letters AS dl INDEXED BY ix_dead_letters_state
        JOIN deliveries AS d ON d.id=dl.origin_id
        WHERE dl.state='open' AND dl.origin_kind='delivery'
)
SELECT e.id FROM incoming_events AS e
WHERE e.status IN ('routed','dead') AND e.routed_at_ms IS NOT NULL AND e.routed_at_ms < ?
    AND e.id NOT IN (SELECT event_id FROM protected)
    AND NOT EXISTS (
        SELECT 1 FROM deliveries AS d WHERE d.event_id=e.id AND (
            d.status NOT IN ('succeeded','dead') OR d.completed_at_ms IS NULL
            OR d.completed_at_ms >= ?
        )
    )
    AND NOT EXISTS (
        SELECT 1 FROM deliveries AS d JOIN delivery_attempts AS a ON a.delivery_id=d.id
        WHERE d.event_id=e.id AND (a.finished_at_ms IS NULL OR a.outcome='started')
    )
ORDER BY e.routed_at_ms, e.id LIMIT ?"""


class _SqliteRetention:
    def __init__(self, session: _SqliteSession) -> None:
        self._session = session

    async def retain(self, cutoff_ms: int, *, limit: int = 100) -> int:
        if type(cutoff_ms) is not int:
            raise ValueConstraintError("retention cutoff must be an integer")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueConstraintError("retention limit must be between 1 and 100")
        async with self._session.transaction() as connection:
            if cutoff_ms <= 0:
                return 0
            async with connection.execute(_CANDIDATES, (cutoff_ms, cutoff_ms, limit)) as cursor:
                rows = await cursor.fetchall()
            try:
                identities = _IDENTITIES.validate_python(tuple(row[0] for row in rows), strict=True)
            except ValidationError:
                raise StorageError("corrupt") from None
            if not identities:
                return 0
            placeholders = ",".join("?" for _ in identities)
            children = f"SELECT id FROM deliveries WHERE event_id IN ({placeholders})"
            statements = (
                f"DELETE FROM delivery_attempts WHERE delivery_id IN ({children})",
                f"DELETE FROM deliveries WHERE event_id IN ({placeholders})",
                f"DELETE FROM incoming_events WHERE id IN ({placeholders})",
            )
            for statement in statements:
                async with connection.execute(statement, identities):
                    pass
        return len(identities)
