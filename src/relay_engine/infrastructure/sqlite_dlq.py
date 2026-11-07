from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from relay_engine.contracts.dlq import DlqAdministrator, DlqReader
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_dlq_reader import _SqliteDlqReader
from relay_engine.infrastructure.sqlite_dlq_requeue import _SqliteDlqAdministrator
from relay_engine.infrastructure.sqlite_inbox import _now_ms
from relay_engine.infrastructure.sqlite_readonly import _open_existing_session


@asynccontextmanager
async def open_dlq_reader(settings: SqliteSettings) -> AsyncIterator[DlqReader]:
    async with _open_existing_session(settings, readonly=True) as session:
        yield _SqliteDlqReader(session)


@asynccontextmanager
async def open_dlq_admin(
    settings: SqliteSettings, *, clock: Callable[[], int] = _now_ms,
) -> AsyncIterator[DlqAdministrator]:
    async with _open_existing_session(settings, readonly=False) as session:
        yield _SqliteDlqAdministrator(session, clock)
