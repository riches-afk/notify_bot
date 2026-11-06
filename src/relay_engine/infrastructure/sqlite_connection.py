import asyncio
import sqlite3
from collections.abc import AsyncIterator, Coroutine, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path

import aiosqlite

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError, StorageErrorCategory
from relay_engine.domain.models import MAX_BATCH_EVENTS, MAX_EVENT_BYTES


@dataclass(frozen=True, slots=True)
class SqliteSettings:
    database: Path
    busy_timeout_ms: int = 5000
    max_event_bytes: int = MAX_EVENT_BYTES
    max_batch_events: int = MAX_BATCH_EVENTS

    def __post_init__(self) -> None:
        if self.busy_timeout_ms <= 0:
            raise ValueConstraintError("busy timeout must be positive")
        if not 0 < self.max_event_bytes <= MAX_EVENT_BYTES:
            raise ValueConstraintError("event size limit is outside supported bounds")
        if not 0 < self.max_batch_events <= MAX_BATCH_EVENTS:
            raise ValueConstraintError("batch size limit is outside supported bounds")


def _category(error: sqlite3.Error) -> StorageErrorCategory:
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    match code:
        case sqlite3.SQLITE_BUSY | sqlite3.SQLITE_LOCKED:
            return "busy"
        case sqlite3.SQLITE_FULL:
            return "full"
        case (
            sqlite3.SQLITE_IOERR | sqlite3.SQLITE_CANTOPEN
            | sqlite3.SQLITE_READONLY | sqlite3.SQLITE_PERM
        ):
            return "io"
        case sqlite3.SQLITE_CORRUPT | sqlite3.SQLITE_NOTADB:
            return "corrupt"
        case sqlite3.SQLITE_CONSTRAINT:
            return "integrity"
        case _:
            return "database"


@contextmanager
def _storage_errors() -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as error:
        raise StorageError(_category(error)) from None
    except OSError:
        raise StorageError("io") from None


async def _drain[T](operation: Coroutine[None, None, T]) -> T:
    """Wait through repeated cancellation so queued SQLite cleanup finishes before unlock."""
    task = asyncio.create_task(operation)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


@asynccontextmanager
async def _open_connection(settings: SqliteSettings) -> AsyncIterator[aiosqlite.Connection]:
    connection = aiosqlite.connect(settings.database, isolation_level=None)
    try:
        with _storage_errors():
            await _drain(connection.__aenter__())
            async with connection.execute("PRAGMA foreign_keys = ON"):
                pass
            async with connection.execute(f"PRAGMA busy_timeout = {settings.busy_timeout_ms}"):
                pass
            async with connection.execute("PRAGMA journal_mode = WAL") as cursor:
                row = await cursor.fetchone()
                if row is None or row[0] != "wal":
                    raise StorageError("schema")
            async with connection.execute("PRAGMA synchronous = FULL"):
                pass
        yield connection
    finally:
        with _storage_errors():
            await _drain(connection.close())
