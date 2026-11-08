import asyncio
import logging
import sqlite3
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import aiosqlite

from relay_engine.contracts.polling import PollingStorage
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, StorageError
from relay_engine.domain.models import SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from relay_engine.infrastructure.sqlite_inbox import open_inbox
from relay_engine.infrastructure.sqlite_polling import open_polling_storage
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.application.blocking_fixture import turn
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class PollingStorageLoggingTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = SqliteSettings(Path(directory.name) / "polling.db")
        self.logger = logging.getLogger("aiosqlite")

    def open_storage(self) -> AbstractAsyncContextManager[PollingStorage]:
        return open_polling_storage(
            self.settings, routing_retry_policy=RoutingRetryPolicy(),
            delivery_retry_policy=DeliveryRetryPolicy(),
        )

    async def test_hides_sql_parameters_when_root_logging_is_debug(self) -> None:
        """Given private data; When polling storage persists it at DEBUG; Then log none of it."""
        snapshot = parse_configuration(
            MINIMAL.replace('"{title}"', '"private-snapshot-marker {title}"'),
            builtin_registry(), ENVIRONMENT,
        ).snapshot
        commit = BatchCommit[DedupPolicy]("feed", SourceBatch(
            events=(SourceEvent(
                external_id="one", content=TextContent(text="private-body-marker"),
            ),),
            has_checkpoint=True, checkpoint="private-cursor-marker",
        ), snapshot.config_hash, ExternalIdDedup())

        with self.assertLogs(level="DEBUG") as captured:
            async with self.open_storage() as storage:
                await storage.inbox.persist_snapshot(snapshot)
                await storage.inbox.commit_batch(commit)
                self.assertEqual(
                    await storage.inbox.get_checkpoint("feed"), "private-cursor-marker",
                )
                self.assertEqual(await storage.inbox.load_snapshot(snapshot.config_hash), snapshot)
            logging.getLogger("application.marker").debug("application-visible")

        recorded = "\n".join(captured.output)
        for marker in ("private-body-marker", "private-cursor-marker", "private-snapshot-marker"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, recorded)

    async def test_restores_logger_when_storage_context_closes(self) -> None:
        """Given user logger state; When storage closes; Then retain it and unrelated logs."""
        user_filter = logging.Filter()
        self.logger.addFilter(user_filter)
        self.addCleanup(self.logger.removeFilter, user_filter)
        previous = (tuple(self.logger.filters), tuple(self.logger.handlers), self.logger.level,
                    self.logger.disabled, self.logger.propagate)

        with self.assertLogs(level="DEBUG") as captured:
            root = logging.getLogger()
            root_state = (tuple(root.handlers), root.level, root.disabled)
            self.logger.debug("driver-before")
            async with self.open_storage():
                self.assertEqual(
                    (tuple(self.logger.handlers), self.logger.level,
                     self.logger.disabled, self.logger.propagate), previous[1:],
                )
                self.assertEqual((tuple(root.handlers), root.level, root.disabled), root_state)
                self.logger.debug("private-owned-marker")
                for name in ("httpx", "httpcore.connection", "urllib3.connectionpool",
                             "requests", "application.marker"):
                    logging.getLogger(name).debug("outside-%s", name)
            self.logger.debug("driver-after")

        recorded = "\n".join(captured.output)
        self.assertIn("driver-before", recorded)
        self.assertIn("driver-after", recorded)
        self.assertNotIn("private-owned-marker", recorded)
        for name in ("httpx", "httpcore.connection", "urllib3.connectionpool",
                     "requests", "application.marker"):
            self.assertIn(f"outside-{name}", recorded)
        self.assertEqual(
            (tuple(self.logger.filters), tuple(self.logger.handlers), self.logger.level,
             self.logger.disabled, self.logger.propagate), previous,
        )

    async def test_keeps_filter_when_overlapping_context_exits_first(self) -> None:
        """Given overlapping owners; When the first exits; Then the second remains guarded."""
        previous = tuple(self.logger.filters)
        with self.assertLogs(level="DEBUG") as captured:
            async with AsyncExitStack() as first, AsyncExitStack() as second:
                await first.enter_async_context(self.open_storage())
                storage = await second.enter_async_context(self.open_storage())
                await first.aclose()
                self.logger.debug("private-still-owned-marker")
                self.assertEqual(await storage.inbox.count_backlog(), 0)
            self.logger.debug("driver-restored")

        self.assertNotIn("private-still-owned-marker", "\n".join(captured.output))
        self.assertIn("driver-restored", "\n".join(captured.output))
        self.assertEqual(tuple(self.logger.filters), previous)

    async def test_restores_filter_when_context_body_raises(self) -> None:
        """Given an open context; When its body fails; Then propagate and restore logging."""
        previous = tuple(self.logger.filters)
        with self.assertLogs(level="DEBUG") as captured:
            with self.assertRaisesRegex(RuntimeError, "body failure"):
                async with self.open_storage():
                    self.logger.debug("private-body-error-marker")
                    raise RuntimeError("body failure")
            self.logger.debug("driver-restored")

        self.assertNotIn("private-body-error-marker", "\n".join(captured.output))
        self.assertIn("driver-restored", "\n".join(captured.output))
        self.assertEqual(tuple(self.logger.filters), previous)

    async def _assert_stop_scope(
        self, *, fail_entry: bool = False, fail_close: bool = False,
    ) -> None:
        previous = tuple(self.logger.filters)
        entered, release = asyncio.Event(), asyncio.Event()
        wrappers: list[asyncio.Task[None]] = []
        original_stop = aiosqlite.Connection.stop
        if fail_entry:
            self.settings = SqliteSettings(self.settings.database / "missing.db")

        def stop(connection: aiosqlite.Connection) -> asyncio.Task[None]:
            self.logger.debug("private-stop-request-marker")
            acknowledgement = original_stop(connection)
            assert acknowledgement is not None

            async def hold_acknowledgement() -> None:
                await acknowledgement
                entered.set()
                await release.wait()
                self.logger.debug("private-stop-tail-marker")
                if fail_close:
                    raise sqlite3.OperationalError("private-close-marker")

            wrapper = asyncio.create_task(hold_acknowledgement())
            wrappers.append(wrapper)
            return wrapper

        async def own_storage() -> None:
            async with self.open_storage():
                self.logger.debug("private-open-marker")

        with self.assertLogs(level="DEBUG") as captured, patch.object(
            aiosqlite.Connection, "stop", stop,
        ):
            task = asyncio.create_task(own_storage())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done(), "guard owner escaped physical close")
                    self.logger.debug("private-held-marker")
                release.set()
                if fail_entry or fail_close:
                    with self.assertRaises(StorageError):
                        await asyncio.wait_for(task, 5)
                else:
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, 5)
                self.logger.debug("driver-restored")
            finally:
                release.set()
                await asyncio.wait_for(
                    asyncio.gather(task, *wrappers, return_exceptions=True), 5,
                )

        self.assertNotIn("private-", "\n".join(captured.output))
        self.assertIn("driver-restored", "\n".join(captured.output))
        self.assertEqual(tuple(self.logger.filters), previous)

    async def test_keeps_filter_when_close_is_cancelled_repeatedly(self) -> None:
        """Given a held stop ack; When closing is cancelled twice; Then guard until drained."""
        await self._assert_stop_scope()

    async def test_restores_filter_when_failed_entry_is_cancelled_repeatedly(self) -> None:
        """Given failed entry; When stop cleanup is cancelled twice; Then guard and restore."""
        await self._assert_stop_scope(fail_entry=True)

    async def test_restores_filter_when_cancelled_close_fails_late(self) -> None:
        """Given a late stop error; When closing is cancelled twice; Then restore after error."""
        await self._assert_stop_scope(fail_close=True)

    async def test_keeps_driver_logging_when_old_openers_are_used(self) -> None:
        """Given legacy openers; When used at DEBUG; Then keep driver logging."""
        with self.assertLogs(level="DEBUG") as captured:
            for opener in (
                open_inbox(self.settings),
                open_routing_inbox(self.settings, retry_policy=RoutingRetryPolicy()),
                open_delivery_inbox(self.settings),
            ):
                async with opener:
                    self.logger.debug("legacy-driver-visible")

        self.assertEqual(sum(record.getMessage() == "legacy-driver-visible"
                             for record in captured.records), 3)
