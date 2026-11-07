import asyncio
from pathlib import Path

from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin, open_dlq_reader
from relay_engine.infrastructure.sqlite_dlq_reader import _SqliteDlqReader
from tests.infrastructure.dlq_fixture import DlqFixture


class DlqReadonlyTests(DlqFixture):
    async def test_does_not_create_database_when_existing_only_opener_cannot_find_it(self) -> None:
        """Given no database; When either port opens; Then fail safely without creating a file."""
        for opener in (open_dlq_reader, open_dlq_admin):
            missing = self.path.parent / "missing-private.db"
            with self.subTest(opener=opener.__name__), self.assertRaises(StorageError) as raised:
                async with opener(SqliteSettings(missing)):
                    self.fail("missing database opened")
            self.assertEqual(raised.exception.category, "io")
            self.assertNotIn("private", str(raised.exception))
            self.assertFalse(missing.exists())

    async def test_rejects_version_when_migration_is_unknown_without_mutating_it(self) -> None:
        """Given an unknown migration; When opening either port; Then preserve the database."""
        self.sql("UPDATE schema_migrations SET version = 2")
        before = self.rows("SELECT * FROM schema_migrations")

        for opener in (open_dlq_reader, open_dlq_admin):
            with self.subTest(opener=opener.__name__), self.assertRaises(StorageError) as raised:
                async with opener(self.settings):
                    self.fail("unknown migration opened")
            self.assertEqual(raised.exception.category, "schema")
        self.assertEqual(self.rows("SELECT * FROM schema_migrations"), before)

    async def test_rejects_schema_when_existing_database_has_no_migration_table(self) -> None:
        """Given an empty existing database; When inspecting; Then do not bootstrap its schema."""
        import sqlite3
        from contextlib import closing

        empty = self.path.parent / "empty.db"
        with closing(sqlite3.connect(empty)):
            pass

        for opener in (open_dlq_reader, open_dlq_admin):
            with self.subTest(opener=opener.__name__), self.assertRaises(StorageError) as raised:
                async with opener(SqliteSettings(empty)):
                    self.fail("empty schema opened")
            self.assertEqual(raised.exception.category, "schema")
        with closing(sqlite3.connect(empty)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM sqlite_schema").fetchall(), [])

    async def test_observes_live_wal_when_writer_keeps_uncheckpointed_commits(self) -> None:
        """Given an active WAL writer; When reading later commits; Then see them without writes."""
        self.assertTrue(await asyncio.to_thread(Path(f"{self.path}-wal").exists))
        async with open_dlq_reader(self.settings) as reader:
            before = await reader.list_dead_letters(limit=50)
            self.sql("""INSERT INTO dead_letters VALUES ('wal-letter', 'delivery', 'orphan',
                'send_unknown', 'private-error', 1800000000124, NULL, 0, 'open');""")

            after = await reader.list_dead_letters(limit=50)

        self.assertEqual(len(after), len(before) + 1)
        self.assertEqual(after[0].id, "wal-letter")

    async def test_denies_mutation_when_reader_connection_is_used(self) -> None:
        """Given the inspection port; When SQLite is asked to write; Then query-only denies it."""
        before = self.rows("SELECT * FROM dead_letters")
        async with open_dlq_reader(self.settings) as reader:
            assert isinstance(reader, _SqliteDlqReader)

            with self.assertRaises(StorageError) as raised:
                async with (reader._session.read() as connection,
                            connection.execute("DELETE FROM dead_letters")):
                    self.fail("readonly connection wrote business state")

        self.assertEqual(raised.exception.category, "io")
        self.assertEqual(self.rows("SELECT * FROM dead_letters"), before)

    async def test_rejects_use_when_reader_context_has_closed(self) -> None:
        """Given a closed reader; When listing; Then fail with the safe closed category."""
        async with open_dlq_reader(self.settings) as reader:
            pass

        with self.assertRaises(StorageError) as raised:
            await reader.list_dead_letters(limit=50)

        self.assertEqual(raised.exception.category, "closed")
