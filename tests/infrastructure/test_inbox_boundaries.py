import asyncio
from pathlib import Path
from unittest.mock import patch

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import JsonContent, SourceBatch, SourceEvent
from relay_engine.infrastructure.sqlite_connection import _open_connection
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, _SqliteInbox, open_inbox
from tests.infrastructure.inbox_fixture import InboxFixture, event


class InboxBoundaryTests(InboxFixture):
    async def test_sets_pragmas_when_each_connection_opens(self) -> None:
        """Given two real connections; When opening them; Then both use all durability pragmas."""
        assert isinstance(self.repository, _SqliteInbox)
        async with _open_connection(self.settings) as second:
            for connection in (self.repository._session._connection, second):
                for name, expected in (("foreign_keys", 1), ("journal_mode", "wal"),
                                       ("synchronous", 2), ("busy_timeout", 5000)):
                    with self.subTest(pragma=name):
                        async with connection.execute(f"PRAGMA {name}") as cursor:
                            row = await cursor.fetchone()

                        assert row is not None
                        self.assertEqual(row[0], expected)

    async def test_rejects_before_begin_when_a_batch_bypasses_model_limits(self) -> None:
        """Given a bypassed model; When ingestion validates it; Then reject before any write."""
        assert isinstance(self.repository, _SqliteInbox)
        traces: list[str] = []
        await self.repository._session._connection.set_trace_callback(traces.append)
        batch = SourceBatch.model_construct(events=(event(),) * 101,
                                             has_checkpoint=True, checkpoint="new")

        with self.assertRaises(ValueConstraintError):
            await self.repository.commit_batch(self.commit(batch))

        self.assertFalse(any("BEGIN" in sql for sql in traces))
        self.assertIsNone(await self.repository.get_checkpoint("feed"))

    async def test_rejects_before_begin_when_mutated_content_exceeds_size_limit(self) -> None:
        """Given oversized nested content; When ingestion prepares it; Then reject before SQL."""
        assert isinstance(self.repository, _SqliteInbox)
        original = SourceEvent(external_id="x", content=JsonContent(value={"text": "small"}))
        batch = SourceBatch(events=(original,), has_checkpoint=True, checkpoint="new")
        original = batch.events[0]
        assert isinstance(original.content, JsonContent)
        assert isinstance(original.content.value, dict)
        original.content.value["text"] = "x" * 262144
        traces: list[str] = []
        await self.repository._session._connection.set_trace_callback(traces.append)

        with self.assertRaises(ValueConstraintError):
            await self.repository.commit_batch(self.commit(batch))

        self.assertFalse(any("BEGIN" in sql for sql in traces))
        self.assertIsNone(await self.repository.get_checkpoint("feed"))

    async def test_preserves_validation_error_when_it_exits_the_public_context(self) -> None:
        """Given invalid input; When it crosses async cleanup; Then retain the typed error."""
        with self.assertRaises(ValueConstraintError):
            async with open_inbox(self.settings) as repository:
                await repository.commit_batch(self.commit(SourceBatch(events=(event(""),))))

    async def test_rejects_live_database_when_used_as_backup_destination(self) -> None:
        """Given the live database path; When backing up onto it; Then refuse before SQLite."""
        with self.assertRaises(ValueConstraintError):
            await self.repository.backup(self.path)

    async def test_classifies_full_when_real_sqlite_page_limit_is_reached(self) -> None:
        """Given no growable pages; When inserting a large event; Then classify FULL safely."""
        assert isinstance(self.repository, _SqliteInbox)
        connection = self.repository._session._connection
        async with connection.execute("PRAGMA page_count") as cursor:
            row = await cursor.fetchone()
        assert row is not None
        async with connection.execute(f"PRAGMA max_page_count = {row[0]}"):
            pass
        large = SourceEvent(external_id="large", content=JsonContent(value="x" * 200_000))

        with self.assertRaises(StorageError) as failure:
            await self.repository.commit_batch(self.commit(SourceBatch(
                events=(large,), has_checkpoint=True, checkpoint="new"
            )))

        self.assertEqual(failure.exception.category, "full")
        self.assertNotIn("large", repr(failure.exception))
        self.assertEqual(self.scalar("SELECT count(*) FROM incoming_events"), 0)
        self.assertIsNone(await self.repository.get_checkpoint("feed"))

    async def test_classifies_io_when_database_parent_does_not_exist(self) -> None:
        """Given an unavailable path; When opening; Then expose no filesystem path in errors."""
        settings = SqliteSettings(Path(self.directory) / "private-path" / "missing.db")

        with self.assertRaises(StorageError) as failure:
            async with open_inbox(settings):
                self.fail("opening must fail")

        self.assertEqual(failure.exception.category, "io")
        self.assertNotIn("private-path", str(failure.exception))

    async def test_classifies_io_when_backup_path_resolution_fails(self) -> None:
        """Given a symlink loop; When resolving backup output; Then report a safe I/O category."""
        loop = Path(self.directory) / "private-loop"
        await asyncio.to_thread(loop.symlink_to, loop)

        with self.assertRaises(StorageError) as failure:
            await self.repository.backup(loop)

        self.assertEqual(failure.exception.category, "io")
        self.assertNotIn("private-loop", repr(failure.exception))

    async def test_sanitizes_preflight_error_when_backup_filesystem_access_fails(self) -> None:
        """Given a filesystem I/O fault; When checking backup output; Then sanitize its error."""
        fault = OSError("private path /credentials/database.db")
        with (
            patch("relay_engine.infrastructure.sqlite_inbox._check_backup_destination",
                  side_effect=fault),
            self.assertRaises(StorageError) as failure,
        ):
            await self.repository.backup(Path(self.directory) / "backup.db")

        self.assertEqual(failure.exception.category, "io")
        self.assertNotIn("credentials", str(failure.exception))
