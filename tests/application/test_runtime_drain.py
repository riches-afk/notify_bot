import asyncio
import threading
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.json_log_format import LogLevel
from relay_engine.infrastructure.json_logging import JsonLogWriter, open_json_logger
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner, read_runtime_snapshot
from tests.application.dispatcher_fixture import turn
from tests.application.runtime_fixture import RuntimeFixture
from tests.application.test_runtime_failures import FalsyFailure


class RuntimeDrainTests(RuntimeFixture):
    async def test_shares_first_budget_when_grace_expires_and_owners_are_cancelled(self) -> None:
        """Given an admitted Source tail; When grace expires; Then keep one budget until drain."""
        entered, expire = asyncio.Event(), asyncio.Event()
        budgets: list[float] = []

        def budget(
            pending: set[asyncio.Future[None]], *, timeout: float,
        ) -> Coroutine[None, None, tuple[set[asyncio.Future[None]], set[asyncio.Future[None]]]]:
            budgets.append(timeout)
            entered.set()

            async def expired() -> tuple[set[asyncio.Future[None]], set[asyncio.Future[None]]]:
                await expire.wait()
                return {item for item in pending if item.done()}, {
                    item for item in pending if not item.done()
                }

            return expired()

        before = asyncio.all_tasks()
        with patch("relay_engine.application.polling_lifecycle.wait", budget):
            running = await self.start_runtime()
            source = self.sources.sources[0]
            source.release.clear()
            polling = asyncio.create_task(self.scheduler.jobs[0].operation())
            await asyncio.wait_for(source.entered.wait(), 5)
            self.runtime.stop()
            await asyncio.wait_for(entered.wait(), 5)
            closing = asyncio.create_task(self.runtime.aclose())
            expire.set()
            await asyncio.wait_for(source.cancelled.wait(), 5)
            try:
                for _ in range(3):
                    running.cancel()
                    closing.cancel()
                    self.runtime.stop()
                    await turn()
                self.assertEqual(len(budgets), 1)
                self.assertLessEqual(budgets[0], 30)
                self.assertFalse(running.done())
                self.assertFalse(closing.done())
                self.assertFalse(source.closed)
                with self.assertRaises(RuntimeStateError):
                    async with open_runtime_owner(self.path):
                        self.fail("lock released with admitted work")
            finally:
                source.release.set()
                await asyncio.wait_for(polling, 5)
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(closing, 5)
        self.assertTrue(source.closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_holds_lock_after_pipeline_exit_when_logger_has_physical_tail(self) -> None:
        """Given held logger close; When pipeline exits; Then release owner only after logger."""
        entered, release = asyncio.Event(), asyncio.Event()

        @asynccontextmanager
        async def logger(
            level: LogLevel, *, log_file: str | None = None, database: Path | None = None,
        ) -> AsyncIterator[JsonLogWriter]:
            async with open_json_logger(level, stream=self.log,
                                        log_file=log_file, database=database) as writer:
                try:
                    yield writer
                finally:
                    entered.set()
                    await release.wait()

        with patch("relay_engine.application.runtime_services.open_json_logger", logger):
            running = await self.start_runtime()
            self.runtime.stop()
            await asyncio.wait_for(entered.wait(), 5)
            try:
                running.cancel()
                self.assertTrue(self.sources.sources[0].closed)
                self.assertTrue(self.clients.clients[0].closed)
                self.assertFalse(running.done())
                with self.assertRaises(RuntimeStateError):
                    async with open_runtime_owner(self.path):
                        self.fail("lock released before logger drain")
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
        self.assertFalse(any(thread.name.startswith("relay-json-log")
                             for thread in threading.enumerate()))

    async def test_publishes_failed_terminal_when_logger_cleanup_is_the_only_failure(self) -> None:
        """Given a cleanup-only failure; When all pipeline resources close; Then finalize failed."""
        failure = FalsyFailure("logger cleanup")

        @asynccontextmanager
        async def logger(
            level: LogLevel, *, log_file: str | None = None, database: Path | None = None,
        ) -> AsyncIterator[JsonLogWriter]:
            async with open_json_logger(level, stream=self.log,
                                        log_file=log_file, database=database) as writer:
                yield writer
            raise failure

        with patch("relay_engine.application.runtime_services.open_json_logger", logger):
            running = await self.start_runtime()
            self.runtime.stop()
            with self.assertRaises(FalsyFailure) as raised:
                await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, failure)
        snapshot = await read_runtime_snapshot(self.path)
        assert snapshot is not None
        self.assertEqual(snapshot.phase, "failed")
