import asyncio
import os
import sqlite3
import sys
import traceback
from pathlib import Path
from unittest.mock import patch

import aiosqlite

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import SourceBatch
from relay_engine.infrastructure.sqlite_backup import backup_database
from relay_engine.infrastructure.sqlite_connection import SqliteSettings, _OwnedConnection
from relay_engine.infrastructure.sqlite_inbox import (
    _check_backup_destination,
    _SqliteInbox,
    open_inbox,
)
from tests.infrastructure.inbox_fixture import event
from tests.infrastructure.operations_backup_fixture import (
    COLD_BACKUP_SCRIPT,
    OperationsBackupFixture,
    database_dump,
)


class OperationsBackupTests(OperationsBackupFixture):
    async def test_creates_nothing_when_source_is_missing(self) -> None:
        """Given a missing source; When backing up; Then create neither source nor destination."""
        missing = self.path.parent / "private-missing.db"
        before = set(self.path.parent.iterdir())

        with self.assertRaises(StorageError) as raised:
            await backup_database(SqliteSettings(missing), destination=self.destination)

        self.assertEqual(raised.exception.category, "io")
        self.assertEqual(set(self.path.parent.iterdir()), before)
        paths = tuple(Path(f"{missing}{suffix}") for suffix in ("", "-wal", "-shm"))
        self.assertFalse(any(path.exists() for path in paths))

    async def test_creates_no_destination_when_source_schema_is_unsupported(self) -> None:
        """Given unsupported schema; When backing up; Then preserve it without output."""
        statements = ("UPDATE schema_migrations SET version = 2", "DROP TABLE schema_migrations")
        for statement in statements:
            with self.subTest(statement=statement):
                self.sql(statement)
                before = database_dump(self.path)
                with self.assertRaises(StorageError) as raised:
                    await backup_database(self.settings, destination=self.destination)
                self.assertEqual(raised.exception.category, "schema")
                self.assertFalse(self.destination.exists())
                self.assertEqual(database_dump(self.path), before)

    async def test_preserves_content_when_destination_already_exists(self) -> None:
        """Given existing output; When backing up; Then refuse without changing its bytes."""
        self.destination.write_bytes(b"existing-private-canary")

        with self.assertRaises(ValueConstraintError):
            await backup_database(self.settings, destination=self.destination)

        self.assertEqual(self.destination.read_bytes(), b"existing-private-canary")

    async def test_refuses_aliases_when_destination_names_the_live_source(self) -> None:
        """Given live path and link aliases; When backing up; Then preserve live state."""
        symlink, hardlink = self.path.parent / "symlink.db", self.path.parent / "hardlink.db"
        symlink.symlink_to(self.path)
        hardlink.hardlink_to(self.path)
        before = database_dump(self.path)

        for destination in (self.path, symlink, hardlink):
            with (
                self.subTest(destination=destination.name), self.assertRaises(ValueConstraintError),
            ):
                await backup_database(self.settings, destination=destination)

        self.assertEqual(database_dump(self.path), before)
        self.assertTrue(symlink.is_symlink())
        self.assertTrue(hardlink.samefile(self.path))

    async def test_refuses_all_entries_when_destination_is_not_a_new_regular_file(self) -> None:
        """Given files, directories, links and FIFOs; When backing up; Then retain them."""
        empty, directory = self.path.parent / "empty.db", self.path.parent / "directory.db"
        dangling, fifo = self.path.parent / "dangling.db", self.path.parent / "fifo.db"
        empty.touch()
        directory.mkdir()
        dangling.symlink_to(self.path.parent / "absent.db")
        os.mkfifo(fifo)
        for destination in (empty, directory, dangling, fifo):
            with (
                self.subTest(destination=destination.name), self.assertRaises(ValueConstraintError),
            ):
                await backup_database(self.settings, destination=destination)
        self.assertEqual(empty.read_bytes(), b"")
        self.assertTrue(directory.is_dir())
        self.assertTrue(dangling.is_symlink())
        self.assertTrue(fifo.exists())

    async def test_requires_existing_parent_when_destination_parent_is_missing(self) -> None:
        """Given an absent parent; When backing up; Then fail without creating directories."""
        destination = self.path.parent / "private-parent" / "backup.db"

        with self.assertRaises(StorageError) as raised:
            await backup_database(self.settings, destination=destination)

        self.assertEqual(raised.exception.category, "io")
        self.assertFalse(destination.parent.exists())
        self.assertNotIn("private-parent", str(raised.exception))

    async def test_restores_committed_state_when_source_has_live_wal(self) -> None:
        """Given committed WAL; When backing up; Then preserve snapshots, checkpoint and IDs."""
        await self.repository.commit_batch(self.commit(SourceBatch(
            events=(event(),), has_checkpoint=True, checkpoint={"cursor": 7},
        )))
        before = database_dump(self.path)
        wal = Path(f"{self.path}-wal")
        self.assertGreater((await asyncio.to_thread(wal.stat)).st_size, 0)

        await backup_database(self.settings, destination=self.destination)

        self.assertEqual(database_dump(self.destination), before)
        self.assertEqual(database_dump(self.path), before)
        self.assertEqual(self.destination.stat().st_mode & 0o777, 0o600)
        async with open_inbox(SqliteSettings(self.destination)) as restored:
            self.assertEqual(await restored.get_checkpoint("feed"), {"cursor": 7})
            self.assertEqual(await restored.list_due_events(self.now, 10),
                             await self.repository.list_due_events(self.now, 10))

    async def test_denies_writes_when_online_backup_reads_source(self) -> None:
        """Given a supported source; When backing up; Then query_only and mode=ro protect it."""
        original = aiosqlite.Connection.backup

        async def checked(
            connection: aiosqlite.Connection, target: aiosqlite.Connection | sqlite3.Connection,
        ) -> None:
            async with connection.execute("PRAGMA query_only") as cursor:
                row = await cursor.fetchone()
                assert row is not None
                self.assertEqual(row[0], 1)
            await connection.execute("PRAGMA query_only = OFF")
            with self.assertRaises(sqlite3.OperationalError):
                await connection.execute("DELETE FROM schema_migrations")
            await original(connection, target)

        with patch.object(aiosqlite.Connection, "backup", checked):
            await backup_database(self.settings, destination=self.destination)

        self.assertEqual(database_dump(self.destination), database_dump(self.path))

    async def test_sanitizes_failure_when_reservation_fails(self) -> None:
        """Given a sensitive OS fault; When reserving output; Then expose only safe I/O."""
        with (
            patch("os.open", side_effect=PermissionError("sensitive-backup-canary")),
            self.assertRaises(StorageError) as raised,
        ):
            await backup_database(self.settings, destination=self.destination)

        self.assertEqual(raised.exception.category, "io")
        self.assertNotIn("canary", "".join(traceback.format_exception(raised.exception)))
        self.assertFalse(self.destination.exists())

    async def test_invalidates_owned_artifact_when_backup_fails_after_writing(self) -> None:
        """Given a late SQLite failure; When backup raises; Then retain an invalid empty file."""
        original = aiosqlite.Connection.backup

        async def fail(
            connection: aiosqlite.Connection, target: aiosqlite.Connection | sqlite3.Connection,
        ) -> None:
            await original(connection, target)
            raise sqlite3.OperationalError("sensitive-backup-canary")

        with (
            patch.object(aiosqlite.Connection, "backup", fail),
            self.assertRaises(StorageError) as err,
        ):
            await backup_database(self.settings, destination=self.destination)

        self.assertEqual(self.destination.read_bytes(), b"")
        self.assertNotIn("canary", "".join(traceback.format_exception(err.exception)))

    async def test_preserves_replacement_when_destination_changes_before_target_open(self) -> None:
        """Given replaced output; When target opens; Then touch only the owned inode."""
        original = _SqliteInbox.backup

        async def replace(repository: _SqliteInbox, destination: Path) -> None:
            self.destination.unlink()
            self.destination.write_bytes(b"replacement-private-canary")
            await original(repository, destination)

        with patch.object(_SqliteInbox, "backup", replace), self.assertRaises(StorageError):
            await backup_database(self.settings, destination=self.destination)

        self.assertEqual(self.destination.read_bytes(), b"replacement-private-canary")

    async def test_reserves_exclusively_when_another_creator_wins_after_preflight(self) -> None:
        """Given a competing creator; When reserving output; Then preserve its file."""
        def compete(database: Path, destination: Path) -> None:
            _check_backup_destination(database, destination)
            destination.write_bytes(b"competing-private-canary")

        with (
            patch("relay_engine.infrastructure.sqlite_backup._check_backup_destination", compete),
            self.assertRaises(ValueConstraintError),
        ):
            await backup_database(self.settings, destination=self.destination)

        self.assertEqual(self.destination.read_bytes(), b"competing-private-canary")

    async def test_creates_no_output_when_source_is_corrupt(self) -> None:
        """Given corrupt source bytes; When backing up; Then sanitize failure without output."""
        source = self.path.parent / "private-corrupt.db"
        source.write_bytes(b"sensitive-backup-canary")

        with self.assertRaises(StorageError) as raised:
            await backup_database(SqliteSettings(source), destination=self.destination)

        self.assertEqual(raised.exception.category, "corrupt")
        self.assertEqual(source.read_bytes(), b"sensitive-backup-canary")
        self.assertFalse(self.destination.exists())
        self.assertNotIn("canary", "".join(traceback.format_exception(raised.exception)))

    async def test_refuses_output_when_destination_has_a_symlink_loop(self) -> None:
        """Given a destination symlink loop; When reserving output; Then refuse and retain it."""
        self.destination.symlink_to(self.destination)

        with self.assertRaises(ValueConstraintError) as raised:
            await backup_database(self.settings, destination=self.destination)

        self.assertNotIn(str(self.destination), str(raised.exception))
        self.assertTrue(self.destination.is_symlink())
        self.assertEqual(self.destination.readlink(), self.destination)

    async def test_invalidates_backup_when_source_stop_acknowledgement_fails(self) -> None:
        """Given a source-close fault; When finishing backup; Then invalidate owned output."""
        original = _OwnedConnection.wait_stopped
        stops = 0

        async def fail_source(connection: _OwnedConnection) -> None:
            nonlocal stops
            await original(connection)
            stops += 1
            if stops == 2:
                raise sqlite3.OperationalError("sensitive-backup-canary")

        with (
            patch.object(_OwnedConnection, "wait_stopped", fail_source),
            self.assertRaises(StorageError) as raised,
        ):
            await backup_database(self.settings, destination=self.destination)

        self.assertEqual(self.destination.read_bytes(), b"")
        self.assertNotIn("canary", "".join(traceback.format_exception(raised.exception)))

    async def test_drains_physical_backup_when_cancelled_repeatedly(self) -> None:
        """Given held work; When cancelled twice; Then drain before close and invalidation."""
        await self.assert_cancel_drains()

    async def test_retrieves_safe_failure_when_cancelled_backup_later_fails(self) -> None:
        """Given a held failing backup; When cancelled twice; Then drain and sanitize failure."""
        await self.assert_cancel_drains(late_failure=True)

    async def test_preserves_primary_error_when_source_cleanup_also_fails(self) -> None:
        """Given backup and close faults; When draining cleanup; Then retain primary identity."""
        await self.assert_primary_error_survives_source_cleanup()

    async def test_processes_original_pending_ids_when_backup_is_restored(self) -> None:
        """Given pending IDs; When restoring and running workers; Then finish those original IDs."""
        await self.assert_restores_pending_work()

    async def test_works_cold_when_sdks_plugins_and_secrets_are_blocked(self) -> None:
        """Given blocked SDKs, plugins and secrets; When backing up cold; Then still succeed."""
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", COLD_BACKUP_SCRIPT, str(self.path), str(self.destination),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2] / "src")},
        )

        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)

        self.assertEqual(process.returncode, 0, stderr.decode())
        self.assertEqual(stdout, b"")
        self.assertEqual(database_dump(self.destination), database_dump(self.path))
