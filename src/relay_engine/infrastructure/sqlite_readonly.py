import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiosqlite

from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_connection import (
    SqliteSettings,
    _close_connection,
    _drain,
    _OwnedConnection,
    _storage_errors,
)
from relay_engine.infrastructure.sqlite_uow import _SqliteSession


async def _verify_version(connection: aiosqlite.Connection) -> None:
    async with connection.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' AND name = 'schema_migrations'"
    ) as cursor:
        if await cursor.fetchone() is None:
            raise StorageError("schema")
    async with connection.execute(
        "SELECT version FROM schema_migrations ORDER BY version",
    ) as cursor:
        versions = tuple(row[0] for row in await cursor.fetchall())
    if versions != (1,):
        raise StorageError("schema")


@asynccontextmanager
async def _open_existing_session(
    settings: SqliteSettings, *, readonly: bool,
) -> AsyncIterator[_SqliteSession]:
    mode = "ro" if readonly else "rw"
    with _storage_errors():
        uri = f"{settings.database.absolute().as_uri()}?mode={mode}"
    connection = _OwnedConnection(uri, uri=True)
    try:
        with _storage_errors():
            await _drain(connection.__aenter__())
        connection.row_factory = sqlite3.Row
        session = _SqliteSession(connection)
        try:
            async with session.read():
                async with connection.execute("PRAGMA foreign_keys = ON"):
                    pass
                async with connection.execute(f"PRAGMA busy_timeout = {settings.busy_timeout_ms}"):
                    pass
                if readonly:
                    async with connection.execute("PRAGMA query_only = ON"):
                        pass
                await _verify_version(connection)
                if not readonly:
                    async with connection.execute("PRAGMA journal_mode = WAL") as cursor:
                        row = await cursor.fetchone()
                        if row is None or row[0] != "wal":
                            raise StorageError("schema")
                    async with connection.execute("PRAGMA synchronous = FULL"):
                        pass
            yield session
        finally:
            await _drain(session.aclose())
    finally:
        with _storage_errors():
            await _drain(_close_connection(connection))


@asynccontextmanager
async def _read_transaction(session: _SqliteSession) -> AsyncIterator[aiosqlite.Connection]:
    async with session.read() as connection:
        try:
            async with connection.execute("BEGIN"):
                pass
            yield connection
        finally:
            await _drain(connection.rollback())
