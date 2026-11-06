import asyncio
import sqlite3
from importlib.resources import files

from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_connection import _storage_errors
from relay_engine.infrastructure.sqlite_uow import _SqliteSession


def _statements() -> tuple[str, ...]:
    script = files("relay_engine.infrastructure.migrations").joinpath("0001_initial.sql").read_text(
        encoding="utf-8"
    )
    statements: list[str] = []
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            statements.append(pending)
            pending = ""
    if pending.strip():
        raise StorageError("schema")
    return tuple(statements)


async def _migrate(session: _SqliteSession, now_ms: int) -> None:
    with _storage_errors():
        statements = await asyncio.to_thread(_statements)
    async with session.transaction() as connection:
        async with connection.execute(statements[0]):
            pass
        async with connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ) as cur:
            rows = await cur.fetchall()
        versions = tuple(row[0] for row in rows)
        if versions:
            if versions != (1,):
                raise StorageError("schema")
            return
        for statement in statements[1:]:
            async with connection.execute(statement):
                pass
        async with connection.execute(
            "INSERT INTO schema_migrations(version, applied_at_ms) VALUES (1, ?)", (now_ms,)
        ):
            pass
