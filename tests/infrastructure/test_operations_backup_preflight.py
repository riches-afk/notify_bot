import asyncio
import gc
import threading
import traceback
from pathlib import Path
from unittest.mock import patch

import aiosqlite

from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_backup import backup_database
from relay_engine.infrastructure.sqlite_inbox import _check_backup_destination
from tests.application.dispatcher_fixture import turn
from tests.infrastructure.operations_backup_fixture import OperationsBackupFixture


class OperationsBackupPreflightTests(OperationsBackupFixture):
    async def _assert_preflight_drains(self, *, late_failure: bool = False) -> None:
        entered, finished = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        original_close = aiosqlite.Connection.close
        closing: list[aiosqlite.Connection] = []
        previous_tasks = asyncio.all_tasks()
        before = set(self.path.parent.iterdir())

        def check(database: Path, destination: Path) -> None:
            loop.call_soon_threadsafe(entered.set)
            try:
                if not release.wait(5):
                    raise TimeoutError("preflight test gate timed out")
                _check_backup_destination(database, destination)
                if late_failure:
                    raise PermissionError("sensitive-preflight-canary")
            finally:
                loop.call_soon_threadsafe(finished.set)

        async def close(connection: aiosqlite.Connection) -> None:
            closing.append(connection)
            await original_close(connection)

        with (
            patch("relay_engine.infrastructure.sqlite_backup._check_backup_destination", check),
            patch.object(aiosqlite.Connection, "close", close),
            patch.object(loop, "call_exception_handler") as diagnostics,
        ):
            task = asyncio.create_task(backup_database(self.settings, destination=self.destination))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                for _ in range(2):
                    task.cancel("sensitive-cancel-canary")
                    for _ in range(4):
                        await turn()
                self.assertFalse(finished.is_set())
                self.assertEqual(
                    closing, [], "source close entered before physical preflight drain",
                )
                self.assertFalse(task.done(), "backup returned before physical preflight drain")
                self.assertFalse(self.destination.exists())
                self.assertEqual(set(self.path.parent.iterdir()), before)
                release.set()
                if late_failure:
                    with self.assertRaises(StorageError) as raised:
                        await asyncio.wait_for(task, 5)
                    self.assertEqual(raised.exception.category, "io")
                    self.assertNotIn(
                        "canary", "".join(traceback.format_exception(raised.exception)),
                    )
                else:
                    with self.assertRaises(asyncio.CancelledError) as cancelled:
                        await asyncio.wait_for(task, 5)
                    self.assertEqual(cancelled.exception.args, ())
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
                await asyncio.wait_for(finished.wait(), 5)
            gc.collect()
            for _ in range(4):
                await turn()
            diagnostics.assert_not_called()
            self.assertEqual(asyncio.all_tasks(), previous_tasks)

        self.assertEqual(len(closing), 1)
        acknowledgement = closing[0].stop()
        self.assertIsNotNone(acknowledgement)
        assert acknowledgement is not None
        self.assertTrue(acknowledgement.done())
        self.assertIs(closing[0].stop(), acknowledgement)
        self.assertEqual(set(self.path.parent.iterdir()), before)

    async def test_drains_preflight_when_cancelled_repeatedly(self) -> None:
        """Given held preflight; When cancelled twice; Then drain before source close or return."""
        await self._assert_preflight_drains()

    async def test_retrieves_safe_error_when_cancelled_preflight_later_fails(self) -> None:
        """Given failing preflight; When cancelled twice; Then drain without orphaned errors."""
        await self._assert_preflight_drains(late_failure=True)
