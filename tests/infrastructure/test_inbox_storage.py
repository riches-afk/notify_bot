import asyncio
import sqlite3
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import UUID

from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, open_inbox
from tests.infrastructure.inbox_fixture import InboxFixture, event


class InboxStorageTests(InboxFixture):
    async def test_keeps_snapshot_when_configuration_changes_after_ingestion(self) -> None:
        """Given one saved snapshot; When persisting another; Then old events keep old rules."""
        from relay_engine.infrastructure.config import parse_configuration
        from relay_engine.infrastructure.registry import builtin_registry
        from tests.unit.config_fixture import ENVIRONMENT, MINIMAL

        await self.repository.commit_batch(self.commit(SourceBatch(events=(event(),))))
        newer = parse_configuration(MINIMAL.replace('"{title}"', '"new {title}"'),
                                    builtin_registry(), ENVIRONMENT).snapshot

        await self.repository.persist_snapshot(newer)

        old_message, = await self.repository.list_due_events(self.now, 10)
        self.assertEqual(old_message.route_config_hash, self.snapshot.config_hash)
        self.assertEqual(await self.repository.load_snapshot(old_message.route_config_hash),
                         self.snapshot)
        self.assertIsNone(await self.repository.load_snapshot("a" * 64))
        self.assertNotIn(ENVIRONMENT["TELEGRAM_APPRISE_URL"],
                         str(self.scalar("SELECT rules_json FROM routing_snapshots LIMIT 1")))

    async def test_bounds_scan_when_only_some_pending_events_are_due(self) -> None:
        """Given statuses and due ties; When scanning twice; Then select a bounded stable order."""
        with patch("relay_engine.infrastructure.inbox_preparation.uuid4",
                   side_effect=[UUID(int=number) for number in range(6)]):
            await self.repository.commit_batch(self.commit(SourceBatch(
                events=tuple(event(name) for name in ("late", "routed", "dead", "b", "a", "c"))
            )))
        self.sql(f"""UPDATE incoming_events SET route_next_attempt_at_ms = {self.now + 1}
            WHERE external_id = 'late';
            UPDATE incoming_events SET status = external_id
            WHERE external_id IN ('routed','dead');""")

        first = await self.repository.list_due_events(self.now, 2)
        second = await self.repository.list_due_events(self.now, 2)

        self.assertEqual(tuple(message.dedup_key for message in first), ("b", "a"))
        self.assertEqual(second, first)
        for limit in (0, -1, 1001):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                await self.repository.list_due_events(self.now, limit)

    async def test_restores_committed_wal_data_when_online_backup_is_taken(self) -> None:
        """Given uncheckpointed committed WAL data; When backing up live; Then restore it."""
        await self.repository.commit_batch(self.commit(SourceBatch(
            events=(event(),), has_checkpoint=True, checkpoint="durable"
        )))
        target = Path(self.directory) / "backup.db"
        wal_stat = await asyncio.to_thread(Path(str(self.path) + "-wal").stat)
        self.assertGreater(wal_stat.st_size, 0)

        await self.repository.backup(target)

        async with open_inbox(SqliteSettings(target)) as restored:
            self.assertEqual(await restored.get_checkpoint("feed"), "durable")
            messages = await restored.list_due_events(self.now, 10)
            self.assertEqual(len(messages), 1)
            self.assertEqual(await restored.load_snapshot(messages[0].route_config_hash),
                             self.snapshot)

    async def test_classifies_busy_when_an_external_writer_holds_the_database(self) -> None:
        """Given another SQLite writer; When the timeout expires; Then report a safe category."""
        async with open_inbox(SqliteSettings(self.path, busy_timeout_ms=1)) as repository:
            with closing(sqlite3.connect(self.path, isolation_level=None)) as blocker:
                blocker.execute("BEGIN IMMEDIATE")
                try:
                    with self.assertRaises(StorageError) as failure:
                        await repository.commit_batch(self.commit(SourceBatch(events=(event(),))))
                finally:
                    blocker.rollback()

            self.assertEqual(failure.exception.category, "busy")
            self.assertNotIn(str(self.path), str(failure.exception))
            self.assertIsNone(await repository.get_checkpoint("feed"))

    async def test_enforces_foreign_keys_when_snapshot_is_missing(self) -> None:
        """Given a missing snapshot; When inserting; Then reject the event and its cursor."""
        original = self.commit(SourceBatch(events=(event(),), has_checkpoint=True, checkpoint=1))
        invalid = BatchCommit(original.source_id, original.batch, "a" * 64, original.dedup_policy)

        with self.assertRaises(StorageError) as failure:
            await self.repository.commit_batch(invalid)

        self.assertEqual(failure.exception.category, "integrity")
        self.assertIsNone(await self.repository.get_checkpoint("feed"))


class MigrationTests(IsolatedAsyncioTestCase):
    async def test_reopens_idempotently_when_migration_was_already_applied(self) -> None:
        """Given migration 0001; When reopening; Then keep schema and original version time."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "inbox.db"
            for now in (1234, 5678):
                async with open_inbox(SqliteSettings(path), clock=partial(int, now)):
                    with closing(sqlite3.connect(path)) as check:
                        versions = check.execute("SELECT * FROM schema_migrations").fetchall()
                        tables = check.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()

                self.assertEqual(versions, [(1, 1234)])
                self.assertTrue({"routing_snapshots", "source_state", "incoming_events",
                                 "deliveries", "delivery_attempts", "dead_letters"}
                                <= {name for name, in tables})

    async def test_rolls_back_migration_when_late_ddl_fails(self) -> None:
        """Given an incompatible table; When a later index DDL fails; Then undo earlier DDL."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "inbox.db"
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("CREATE TABLE deliveries (id TEXT PRIMARY KEY)")
                connection.commit()

            with self.assertRaises(StorageError):
                async with open_inbox(SqliteSettings(path)):
                    self.fail("migration must fail")

            with closing(sqlite3.connect(path)) as check:
                names = check.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            self.assertEqual(names, [("deliveries",)])

    async def test_rejects_database_when_version_is_newer_than_the_program(self) -> None:
        """Given a future schema; When opening; Then refuse to reinterpret it as version one."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "future.db"
            with closing(sqlite3.connect(path)) as connection:
                connection.executescript("CREATE TABLE schema_migrations "
                                         "(version INTEGER PRIMARY KEY, applied_at_ms INTEGER);"
                                         "INSERT INTO schema_migrations VALUES (2, 0);")

            with self.assertRaises(StorageError) as failure:
                async with open_inbox(SqliteSettings(path)):
                    self.fail("future schema must fail")

            self.assertEqual(failure.exception.category, "schema")
