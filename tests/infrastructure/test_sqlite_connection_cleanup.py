import asyncio
import gc
import sqlite3
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import aiosqlite

from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_connection import (
    SqliteSettings,
    _drain,
    _open_connection,
    _OwnedConnection,
)
from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin, open_dlq_reader


async def _callbacks() -> None:
    for _ in range(4):
        barrier = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(barrier.set_result, None)
        await barrier


class SqliteConnectionCleanupTests(IsolatedAsyncioTestCase):
    async def _assert_failed_open(
        self, opener: Callable[[SqliteSettings], AbstractAsyncContextManager[object]],
        *, cancel: bool = False,
    ) -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        wrappers: list[asyncio.Task[object]] = []
        connections: list[aiosqlite.Connection] = []
        original_stop = aiosqlite.Connection.stop

        async def hold_ack(ack: asyncio.Future[object]) -> object:
            result = await ack
            entered.set()
            await release.wait()
            return result

        def stop(connection: aiosqlite.Connection) -> asyncio.Future[object]:
            ack = original_stop(connection)
            assert ack is not None
            wrapper = asyncio.create_task(hold_ack(ack))
            wrappers.append(wrapper)
            connections.append(connection)
            return wrapper

        with TemporaryDirectory() as directory:
            database = Path(directory) / "missing-parent" / "synthetic-private.db"

            async def open_missing() -> None:
                async with opener(SqliteSettings(database)):
                    self.fail("missing database opened")

            with patch.object(aiosqlite.Connection, "stop", stop):
                task = asyncio.create_task(open_missing())
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    await _callbacks()
                    self.assertFalse(task.done(), "opener exited before first stop acknowledgement")
                    self.assertIs(connections[0].stop(), wrappers[0])
                    self.assertIs(connections[0].stop(), wrappers[0])
                    self.assertEqual(len(wrappers), 1)
                    if cancel:
                        for _ in range(2):
                            task.cancel("synthetic-private-cancellation")
                            await _callbacks()
                            self.assertFalse(task.done(), "cancellation escaped stop cleanup")
                    release.set()
                    with self.assertRaises(StorageError) as raised:
                        await asyncio.wait_for(task, 5)
                    self.assertEqual(raised.exception.category, "io")
                    self.assertNotIn("private", str(raised.exception))
                    self.assertFalse(database.exists())
                    self.assertEqual(len(wrappers), 1)
                finally:
                    release.set()
                    await asyncio.wait_for(
                        asyncio.gather(task, *wrappers, return_exceptions=True), 5,
                    )

    async def test_waits_for_first_stop_when_writable_connect_fails(self) -> None:
        """Given a held stop ack; When writable connect fails; Then wait before safe failure."""
        await self._assert_failed_open(_open_connection)

    async def test_waits_for_first_stop_when_reader_connect_fails(self) -> None:
        """Given a held stop ack; When read-only connect fails; Then wait before safe failure."""
        await self._assert_failed_open(open_dlq_reader)

    async def test_waits_for_first_stop_when_admin_connect_fails(self) -> None:
        """Given a held stop ack; When admin connect fails; Then wait before safe failure."""
        await self._assert_failed_open(open_dlq_admin)

    async def test_keeps_connect_error_when_writable_cleanup_is_cancelled_twice(self) -> None:
        """Given failed writable connect; When cancelled twice; Then drain and retain I/O error."""
        await self._assert_failed_open(_open_connection, cancel=True)

    async def test_keeps_connect_error_when_reader_cleanup_is_cancelled_twice(self) -> None:
        """Given failed reader connect; When cancelled twice; Then drain and retain I/O error."""
        await self._assert_failed_open(open_dlq_reader, cancel=True)

    async def test_keeps_connect_error_when_admin_cleanup_is_cancelled_twice(self) -> None:
        """Given failed admin connect; When cancelled twice; Then drain and retain I/O error."""
        await self._assert_failed_open(open_dlq_admin, cancel=True)

    async def test_stops_once_when_first_acknowledgement_is_none(self) -> None:
        """Given an unstarted connection; When stop returns None; Then request no second stop."""
        connection = _OwnedConnection(":memory:")

        with patch.object(aiosqlite.Connection, "stop", autospec=True, return_value=None) as stop:
            first = connection.stop()
            second = connection.stop()
            await connection.wait_stopped()

        self.assertIsNone(first)
        self.assertIsNone(second)
        stop.assert_called_once_with(connection)

    async def _assert_late_error(self) -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        error = sqlite3.OperationalError("synthetic-private-sql")

        async def operation() -> None:
            entered.set()
            await release.wait()
            raise error

        task = asyncio.create_task(_drain(operation()))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            for _ in range(2):
                task.cancel("synthetic-private-cancellation")
                await _callbacks()
                self.assertFalse(task.done())
            release.set()
            with self.assertRaises(sqlite3.OperationalError) as raised:
                await task
            self.assertIs(raised.exception, error)
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_retrieves_error_without_diagnostics_when_drain_is_cancelled_twice(self) -> None:
        """Given a late SQLite error; When cancelled twice; Then raise it without diagnostics."""
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()
        messages: list[str] = []

        def record(loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
            messages.append(str(context["message"]))

        loop.set_exception_handler(record)
        try:
            await self._assert_late_error()
            gc.collect()
            await _callbacks()
            self.assertEqual(messages, [])
        finally:
            loop.set_exception_handler(previous)

    async def test_defers_argumentless_cancellation_when_drain_succeeds(self) -> None:
        """Given held successful work; When cancelled twice; Then finish before new cancellation."""
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def operation() -> int:
            entered.set()
            await release.wait()
            finished.set()
            return 42

        task = asyncio.create_task(_drain(operation()))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            for _ in range(2):
                task.cancel("synthetic-private-cancellation")
                await _callbacks()
                self.assertFalse(task.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError) as raised:
                await task
            self.assertTrue(finished.is_set())
            self.assertEqual(raised.exception.args, ())
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_preserves_internal_cancellation_when_operation_cancels_itself(self) -> None:
        """Given internal cancellation; When draining; Then preserve the original exception."""
        error = asyncio.CancelledError("synthetic-internal-cancellation")

        async def operation() -> None:
            raise error

        with self.assertRaises(asyncio.CancelledError) as raised:
            await _drain(operation())

        self.assertIs(raised.exception, error)
