import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict
from pathlib import Path
from shutil import disk_usage
from typing import Final, Literal

from pydantic import TypeAdapter, ValidationError

from relay_engine.contracts.operations import OperationsReader
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.operations import DatabaseSample, QueueItem, StorageFootprint
from relay_engine.infrastructure.sqlite_connection import SqliteSettings, _drain, _storage_errors
from relay_engine.infrastructure.sqlite_dlq_decode import _decode
from relay_engine.infrastructure.sqlite_inbox import _now_ms
from relay_engine.infrastructure.sqlite_polling import _RejectPollingSql
from relay_engine.infrastructure.sqlite_readonly import _open_existing_session, _read_transaction
from relay_engine.infrastructure.sqlite_uow import _SqliteSession

_SAMPLE: Final = TypeAdapter(DatabaseSample)
_QUEUE_ITEM: Final = TypeAdapter(QueueItem)
_COUNTS: Final = """SELECT
    (SELECT COUNT(*) FROM incoming_events WHERE status='pending') AS pending_events,
    (SELECT COUNT(*) FROM incoming_events WHERE status='routed') AS routed_events,
    (SELECT COUNT(*) FROM incoming_events WHERE status='dead') AS dead_events,
    (SELECT COUNT(*) FROM deliveries WHERE status='pending') AS pending_deliveries,
    (SELECT COUNT(*) FROM deliveries WHERE status='sending') AS sending_deliveries,
    (SELECT COUNT(*) FROM deliveries WHERE status='retry') AS retry_deliveries,
    (SELECT COUNT(*) FROM deliveries WHERE status='succeeded') AS succeeded_deliveries,
    (SELECT COUNT(*) FROM deliveries WHERE status='dead') AS dead_deliveries,
    (SELECT COUNT(*) FROM dead_letters WHERE state='open' AND origin_kind='routing')
        AS open_routing_dlq,
    (SELECT COUNT(*) FROM dead_letters WHERE state='open' AND origin_kind='delivery')
        AS open_delivery_dlq,
    (SELECT MIN(oldest) FROM (
        SELECT MIN(received_at_ms) AS oldest FROM incoming_events WHERE status='pending'
        UNION ALL
        SELECT MIN(created_at_ms) FROM deliveries WHERE status IN ('pending','retry','sending')
    )) AS oldest_pending_at_ms"""
_QUEUE: Final = """SELECT 'routing' AS kind, id, id AS event_id, status,
        route_next_attempt_at_ms AS next_attempt_at_ms, route_attempts AS attempts
    FROM incoming_events WHERE status='pending' AND (? IS NULL OR ?='pending')
    UNION ALL
    SELECT 'delivery' AS kind, id, event_id, status, next_attempt_at_ms, attempts
    FROM deliveries WHERE status IN ('pending','sending','retry') AND (? IS NULL OR status=?)
    ORDER BY next_attempt_at_ms, kind, id LIMIT ?"""


@contextmanager
def _operations_logging() -> Iterator[None]:
    logger = logging.getLogger("aiosqlite")
    reject = _RejectPollingSql()
    logger.addFilter(reject)
    try:
        yield
    finally:
        logger.removeFilter(reject)


def _footprint(database: Path) -> StorageFootprint:
    with _storage_errors():
        sampled_at_ms = _now_ms()
        resolved = database.resolve()
        database_bytes = resolved.stat().st_size
        try:
            wal_bytes = Path(f"{resolved}-wal").stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        return StorageFootprint(
            sampled_at_ms, database_bytes, wal_bytes, disk_usage(resolved.parent).free,
        )


class _SqliteOperationsReader:
    def __init__(self, session: _SqliteSession, database: Path) -> None:
        self._session = session
        self._database = database

    async def probe(self) -> None:
        async with self._session.read() as connection, connection.execute("""SELECT
            EXISTS(SELECT 1 FROM incoming_events), EXISTS(SELECT 1 FROM deliveries),
            EXISTS(SELECT 1 FROM delivery_attempts), EXISTS(SELECT 1 FROM dead_letters),
            EXISTS(SELECT 1 FROM routing_snapshots), EXISTS(SELECT 1 FROM source_state)
        """) as cursor:
            await cursor.fetchone()

    async def sample(self, now_ms: int) -> DatabaseSample:
        if type(now_ms) is not int or now_ms < 0:
            raise ValueConstraintError("sample time must be a nonnegative integer")
        async with (
            _read_transaction(self._session) as connection,
            connection.execute(_COUNTS) as cursor,
        ):
            row = await cursor.fetchone()
        assert row is not None
        footprint = await _drain(asyncio.to_thread(_footprint, self._database))
        try:
            encoded = json.dumps(dict(row) | {
                "as_of_ms": now_ms, "footprint": asdict(footprint),
            }, allow_nan=False)
            return _SAMPLE.validate_json(encoded, strict=True)
        except (ValidationError, TypeError, ValueError):
            raise StorageError("corrupt") from None

    async def list_queue(
        self, *, limit: int = 50, status: Literal["pending", "sending", "retry"] | None = None,
    ) -> tuple[QueueItem, ...]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueConstraintError("queue limit must be between 1 and 1000")
        if status not in (None, "pending", "sending", "retry"):
            raise ValueConstraintError("queue status must describe active work")
        async with self._session.read() as connection, connection.execute(
            _QUEUE, (status, status, status, status, limit),
        ) as cursor:
            return tuple(_decode(_QUEUE_ITEM, row) for row in await cursor.fetchall())


@asynccontextmanager
async def open_operations_reader(settings: SqliteSettings) -> AsyncIterator[OperationsReader]:
    with _operations_logging():
        async with _open_existing_session(settings, readonly=True) as session:
            yield _SqliteOperationsReader(session, settings.database)
