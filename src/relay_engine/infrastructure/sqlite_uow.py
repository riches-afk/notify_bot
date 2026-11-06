import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiosqlite

from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_connection import _drain, _storage_errors


class _SqliteSession:
    def __init__(self, connection: aiosqlite.Connection) -> None:
        self._connection = connection
        self._lock = asyncio.Lock()
        self._active = True

    @asynccontextmanager
    async def read(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._lock:
            if not self._active:
                raise StorageError("closed")
            with _storage_errors():
                yield self._connection

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._lock:
            if not self._active:
                raise StorageError("closed")
            with _storage_errors():
                committed = False
                try:
                    async with self._connection.execute("BEGIN IMMEDIATE"):
                        pass
                    yield self._connection
                    await self._connection.commit()
                    committed = True
                finally:
                    if not committed:
                        await _drain(self._connection.rollback())

    async def aclose(self) -> None:
        async with self._lock:
            self._active = False
