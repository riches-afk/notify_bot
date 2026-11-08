from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import patch

from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy, StorageError
from relay_engine.domain.models import JsonValue, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.polling import SourceError, SourceErrorCode
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.application.source_runner_fixture import SourceRunnerFixture


class SourceRunnerErrorTests(SourceRunnerFixture):
    async def test_reports_fixed_reason_when_source_raises_an_expected_failure(self) -> None:
        """Given an upstream failure; When polling; Then report its fixed code and keep cursor."""
        await self.seed_checkpoint("before")
        codes: tuple[SourceErrorCode, ...] = (
            "request", "response", "decode", "mapping", "checkpoint", "limit",
        )
        runner = self.runner()

        for code in codes:
            with self.subTest(code=code):
                self.source.error = SourceError(code)
                await runner.run_once()

        self.assertEqual(self.reports.items,
                         [PollingReport("feed", "poll_failed", code) for code in codes])
        self.assertEqual(self.repository.commits, [])
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(self.notifications, [])

    async def test_propagates_unchanged_when_plugin_raises_an_unexpected_error(self) -> None:
        """Given a plugin defect; When fetch raises; Then preserve identity without poll failure."""
        errors = (RuntimeError("private plugin defect"), TimeoutError("not a logical deadline"),
                  ValueConstraintError("plugin logic defect"))
        for error in errors:
            with self.subTest(error=type(error)):
                self.source.error = error

                with self.assertRaises(type(error)) as raised:
                    await self.runner().run_once()

                self.assertIs(raised.exception, error)
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.repository.commits, [])

    async def test_propagates_unchanged_when_storage_commit_fails(self) -> None:
        """Given a storage fault; When commit fails; Then it is fatal rather than poll failure."""
        error = StorageError("full")

        async def fail(commit: BatchCommit[DedupPolicy]) -> int:
            raise error

        with patch.object(self.repository, "commit_batch", fail), self.assertRaises(
            StorageError,
        ) as raised:
            await self.runner().run_once()

        self.assertIs(raised.exception, error)
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.notifications, [])
        self.assertIsNone(await self.inbox.get_checkpoint("feed"))

    async def test_propagates_when_checkpoint_read_has_a_storage_fault(self) -> None:
        """Given an unreadable cursor; When starting fetch; Then stop before plugin invocation."""
        error = StorageError("corrupt")

        async def fail(source_id: str) -> JsonValue:
            raise error

        with patch.object(self.repository, "get_checkpoint", fail), self.assertRaises(
            StorageError,
        ) as raised:
            await self.runner().run_once()

        self.assertIs(raised.exception, error)
        self.assertEqual(self.source.checkpoints, [])
        self.assertEqual(self.reports.items, [])

    async def test_propagates_when_backlog_count_has_a_storage_fault(self) -> None:
        """Given a failed backlog read; When polling; Then preserve the fault and skip fetch."""
        error = StorageError("busy")

        async def fail() -> int:
            raise error

        with patch.object(self.repository, "count_backlog", fail), self.assertRaises(
            StorageError,
        ) as raised:
            await self.runner().run_once()

        self.assertIs(raised.exception, error)
        self.assertEqual(self.source.checkpoints, [])
        self.assertEqual(self.reports.items, [])

    async def test_rejects_without_progress_when_sqlite_batch_limit_is_exceeded(self) -> None:
        """Given strict storage limits; When a valid batch exceeds them; Then reject atomically."""
        await self.seed_checkpoint("before")
        self.repository.inbox = await self.stack.enter_async_context(open_routing_inbox(
            SqliteSettings(self.path, max_batch_events=1), retry_policy=RoutingRetryPolicy(),
        ))
        self.source.batch = SourceBatch(
            events=tuple(SourceEvent(external_id=identity, content=TextContent(text="data"))
                         for identity in ("first", "second")),
            has_checkpoint=True, checkpoint="after",
        )

        await self.runner().run_once()

        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(await self.inbox.list_due_events(self.now, 10), ())
        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_failed", "mapping")])
        self.assertEqual(self.notifications, [])

    async def test_propagates_when_commit_raises_an_unexpected_defect(self) -> None:
        """Given a repository defect; When commit raises; Then preserve it without poll failure."""
        error = RuntimeError("repository defect")

        async def fail(commit: BatchCommit[DedupPolicy]) -> int:
            raise error

        with patch.object(self.repository, "commit_batch", fail), self.assertRaises(
            RuntimeError,
        ) as raised:
            await self.runner().run_once()

        self.assertIs(raised.exception, error)
        self.assertEqual(self.reports.items, [])
        self.assertEqual(self.notifications, [])

    async def test_preserves_traceback_when_source_error_crosses_a_contextmanager(self) -> None:
        """Given SourceError; When contextlib restores its traceback; Then report normally."""
        error = SourceError("decode")

        @asynccontextmanager
        async def upstream() -> AsyncIterator[None]:
            yield

        async def fail(checkpoint: JsonValue) -> SourceBatch:
            async with upstream():
                raise error

        with patch.object(self.source, "fetch", fail):
            await self.runner().run_once()

        self.assertIsNotNone(error.__traceback__)
        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_failed", "decode")])
