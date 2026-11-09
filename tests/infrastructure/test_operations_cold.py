import asyncio
import logging
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_maintenance import (
    migrate_database,
    open_maintenance_repository,
)
from relay_engine.infrastructure.sqlite_operations import (
    _SqliteOperationsReader,
    open_operations_reader,
)
from tests.infrastructure.dlq_fixture import DlqFixture


class OperationsColdTests(DlqFixture):
    async def test_creates_nothing_when_existing_database_is_missing(self) -> None:
        """Given no database/parent; When opening cold ports; Then create no filesystem entries."""
        before = set(self.path.parent.iterdir())
        for opener in (open_operations_reader, open_maintenance_repository):
            for missing in (self.path.parent / "missing.db", self.path.parent / "absent" / "db"):
                with self.subTest(opener=opener.__name__, name=missing.name):
                    with self.assertRaises(StorageError) as raised:
                        async with opener(SqliteSettings(missing)):
                            self.fail("missing database opened")
                    self.assertEqual(raised.exception.category, "io")
        self.assertEqual(set(self.path.parent.iterdir()), before)

    async def test_preserves_unknown_schema_when_existing_ports_are_opened(self) -> None:
        """Given unknown schema; When opening; Then refuse without schema or data mutations."""
        self.sql("UPDATE schema_migrations SET version=99")
        before = self.rows("SELECT * FROM schema_migrations")
        for opener in (open_operations_reader, open_maintenance_repository):
            with self.subTest(opener=opener.__name__), self.assertRaises(StorageError) as raised:
                async with opener(self.settings):
                    self.fail("unsupported schema opened")
            self.assertEqual(raised.exception.category, "schema")
        self.assertEqual(self.rows("SELECT * FROM schema_migrations"), before)

    async def test_does_not_initialize_when_existing_database_is_empty(self) -> None:
        """Given an empty SQLite file; When opening existing-only ports; Then leave schema empty."""
        path = self.path.parent / "empty.db"
        with closing(sqlite3.connect(path)):
            pass
        for opener in (open_operations_reader, open_maintenance_repository):
            with self.assertRaises(StorageError) as raised:
                async with opener(SqliteSettings(path)):
                    self.fail("empty schema opened")
            self.assertEqual(raised.exception.category, "schema")
        with closing(sqlite3.connect(path)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM sqlite_schema").fetchall(), [])

    async def test_preserves_all_rows_when_cold_reader_is_used(self) -> None:
        """Given durable rows; When probing/sampling/listing; Then write no business data."""
        tables = ("sqlite_schema", "schema_migrations", "routing_snapshots", "source_state",
                  "incoming_events", "deliveries", "delivery_attempts", "dead_letters")
        before = tuple(self.rows(f"SELECT * FROM {table}") for table in tables)
        async with open_operations_reader(self.settings) as reader:
            await reader.probe()
            await reader.sample(self.now)
            await reader.list_queue()
        self.assertEqual(tuple(self.rows(f"SELECT * FROM {table}") for table in tables), before)

    async def test_denies_writes_when_reader_connection_is_used(self) -> None:
        """Given a cold reader; When a write is attempted; Then SQLite query_only refuses it."""
        async with open_operations_reader(self.settings) as reader:
            assert isinstance(reader, _SqliteOperationsReader)
            async with reader._session.read() as connection, connection.execute(
                "PRAGMA query_only",
            ) as cursor:
                row = await cursor.fetchone()
                assert row is not None
                self.assertEqual(tuple(row), (1,))
            with self.assertRaises(StorageError) as raised:
                async with reader._session.read() as connection, connection.execute(
                    "DELETE FROM incoming_events",
                ):
                    self.fail("read-only connection wrote")
        self.assertEqual(raised.exception.category, "io")

    async def test_observes_committed_wal_when_writer_remains_live(self) -> None:
        """Given an open WAL writer; When it commits; Then an existing reader sees new state."""
        async with open_operations_reader(self.settings) as reader:
            before = await reader.sample(self.now)
            self.sql("UPDATE deliveries SET status='retry'")
            after = await reader.sample(self.now)
        self.assertTrue(await asyncio.to_thread(Path(f"{self.path}-wal").exists))
        self.assertEqual((before.retry_deliveries, after.retry_deliveries), (0, 2))

    async def test_fails_safely_when_probe_cannot_read_required_table(self) -> None:
        """Given supported version but missing table; When probed; Then report safe failure."""
        self.sql("DROP TABLE deliveries")
        async with open_operations_reader(self.settings) as reader:
            with self.assertRaises(StorageError) as raised:
                await reader.probe()
        self.assertEqual(raised.exception.category, "database")

    async def test_fails_closed_when_reader_outlives_context(self) -> None:
        """Given an expired port; When probed; Then reject use with the fixed closed category."""
        async with open_operations_reader(self.settings) as reader:
            pass
        with self.assertRaises(StorageError) as raised:
            await reader.probe()
        self.assertEqual(raised.exception.category, "closed")

    async def test_imports_no_adapters_when_reader_is_used_in_fresh_process(self) -> None:
        """Given a cold interpreter; When reading; Then import no plugins/SDKs or secret lookup."""
        script = """import asyncio, sys
from pathlib import Path
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_operations import open_operations_reader
async def main():
    async with open_operations_reader(SqliteSettings(Path(sys.argv[1]))) as reader:
        await reader.probe()
        await reader.sample(1)
        await reader.list_queue()
asyncio.run(main())
for name in sys.modules:
    assert not name.startswith(('relay_engine.sources.', 'relay_engine.clients.',
        'relay_engine.processing.', 'relay_engine.application.', 'apprise', 'httpx',
        'websockets', 'apscheduler')), name
"""
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, str(self.path), env=dict(os.environ, PYTHONPATH="src"),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        self.assertEqual((process.returncode, stdout, stderr), (0, b"", b""))

    async def test_guards_driver_when_operational_contexts_are_owned(self) -> None:
        """Given DEBUG logging; When cold ports operate; Then suppress driver only while owned."""
        logger = logging.getLogger("aiosqlite")
        previous = (tuple(logger.filters), logger.level)
        with self.assertLogs(level="DEBUG") as captured:
            for opener in (open_operations_reader, open_maintenance_repository):
                async with opener(self.settings):
                    logger.debug("private-driver-marker")
                    logging.getLogger("application.marker").debug("outside-marker")
            logger.debug("driver-restored")
        self.assertNotIn("private", "\n".join(captured.output))
        self.assertIn("outside-marker", "\n".join(captured.output))
        self.assertIn("driver-restored", "\n".join(captured.output))
        self.assertEqual((tuple(logger.filters), logger.level), previous)

    async def test_initializes_only_when_explicit_migration_is_called(self) -> None:
        """Given a new database path; When migrated; Then support cold operational reads."""
        settings = SqliteSettings(self.path.parent / "new.db")
        await migrate_database(settings)
        async with open_operations_reader(settings) as reader:
            await reader.probe()
            self.assertEqual((await reader.sample(self.now)).pending_events, 0)

    async def test_preserves_rows_when_explicit_migration_is_repeated(self) -> None:
        """Given durable state; When migration repeats; Then retain all historical rows."""
        before = self.rows("SELECT * FROM incoming_events")
        await migrate_database(self.settings)
        self.assertEqual(self.rows("SELECT * FROM incoming_events"), before)
