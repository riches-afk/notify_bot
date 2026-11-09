from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from relay_engine.contracts.operations import MaintenanceRepository
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_inbox import open_inbox
from relay_engine.infrastructure.sqlite_operations import _operations_logging
from relay_engine.infrastructure.sqlite_readonly import _open_existing_session
from relay_engine.infrastructure.sqlite_retention import _SqliteRetention


@asynccontextmanager
async def open_maintenance_repository(
    settings: SqliteSettings,
) -> AsyncIterator[MaintenanceRepository]:
    with _operations_logging():
        async with _open_existing_session(settings, readonly=False) as session:
            yield _SqliteRetention(session)


async def migrate_database(settings: SqliteSettings) -> None:
    with _operations_logging():
        async with open_inbox(settings):
            pass
