import asyncio
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Final
from unittest.mock import patch

import aiosqlite

from relay_engine.application.delivery import open_delivery
from relay_engine.application.routing import open_routing
from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, StorageError
from relay_engine.domain.models import SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit, CandidateQuery, ClaimQuery
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings, _OwnedConnection
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from tests.application.dispatcher_fixture import (
    DispatchFactory,
    UnusedSecrets,
    dispatch_config,
    dispatch_snapshot,
    turn,
)
from tests.infrastructure.inbox_fixture import InboxFixture

COLD_BACKUP_SCRIPT: Final = """
import asyncio, sys
from pathlib import Path
for name in ('apprise', 'httpx', 'apscheduler', 'websockets', 'relay_engine.application',
             'relay_engine.clients', 'relay_engine.sources', 'relay_engine.infrastructure.registry',
             'relay_engine.infrastructure.config', 'relay_engine.infrastructure.secrets'):
    sys.modules[name] = None
from relay_engine.infrastructure.sqlite_backup import backup_database
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
asyncio.run(backup_database(SqliteSettings(Path(sys.argv[1])), destination=Path(sys.argv[2])))
"""


def database_dump(path: Path) -> tuple[str, ...]:
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as connection:
        return tuple(connection.iterdump())


def rows(path: Path, statement: str) -> tuple[tuple[str | int | None, ...], ...]:
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as connection:
        result: list[tuple[str | int | None, ...]] = connection.execute(statement).fetchall()
        return tuple(result)


class OperationsBackupFixture(InboxFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.destination = self.path.parent / "backup.db"

    async def assert_cancel_drains(self, *, late_failure: bool = False) -> None:
        from relay_engine.infrastructure.sqlite_backup import backup_database

        entered, finished = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        original_backup = aiosqlite.Connection.backup
        original_close = aiosqlite.Connection.close
        closed: list[aiosqlite.Connection] = []

        def pause(status: int, remaining: int, total: int) -> None:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError("backup test gate timed out")

        async def backup(
            connection: aiosqlite.Connection, target: aiosqlite.Connection | sqlite3.Connection,
        ) -> None:
            try:
                await original_backup(connection, target, pages=1, progress=pause, sleep=0)
                if late_failure:
                    raise sqlite3.OperationalError("sensitive-backup-canary")
            finally:
                finished.set()

        async def close(connection: aiosqlite.Connection) -> None:
            self.assertTrue(finished.is_set(), "connection closed before physical backup drain")
            await original_close(connection)
            closed.append(connection)

        with (
            patch.object(aiosqlite.Connection, "backup", backup),
            patch.object(aiosqlite.Connection, "close", close),
        ):
            task = asyncio.create_task(backup_database(self.settings, destination=self.destination))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                for _ in range(2):
                    task.cancel("sensitive-cancel-canary")
                    for _ in range(4):
                        await turn()
                    self.assertFalse(task.done())
                    self.assertEqual(closed, [])
                release.set()
                expected = StorageError if late_failure else asyncio.CancelledError
                with self.assertRaises(expected) as raised:
                    await asyncio.wait_for(task, 5)
                self.assertNotIn("canary", str(raised.exception))
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(len(closed), 2)
        for connection in closed:
            acknowledgement = connection.stop()
            self.assertIsNotNone(acknowledgement)
            assert acknowledgement is not None
            self.assertTrue(acknowledgement.done())
            self.assertIs(connection.stop(), acknowledgement)
        self.assertEqual(self.destination.read_bytes(), b"")

    async def assert_primary_error_survives_source_cleanup(self) -> None:
        from relay_engine.infrastructure.sqlite_backup import backup_database

        primary, cleanup = StorageError("full"), StorageError("io")
        original_backup = aiosqlite.Connection.backup
        original_stop = _OwnedConnection.wait_stopped
        stops = 0

        async def fail_backup(
            connection: aiosqlite.Connection, target: aiosqlite.Connection | sqlite3.Connection,
        ) -> None:
            await original_backup(connection, target)
            raise primary

        async def fail_source(connection: _OwnedConnection) -> None:
            nonlocal stops
            await original_stop(connection)
            stops += 1
            if stops == 2:
                raise cleanup

        before = set(self.path.parent.iterdir())
        with (
            patch.object(aiosqlite.Connection, "backup", fail_backup),
            patch.object(_OwnedConnection, "wait_stopped", fail_source),
            self.assertRaises(StorageError) as raised,
        ):
            await backup_database(self.settings, destination=self.destination)

        self.assertIs(raised.exception, primary)
        self.assertEqual(stops, 2)
        self.assertEqual(self.destination.read_bytes(), b"")
        self.assertEqual(set(self.path.parent.iterdir()), before | {self.destination})

    async def assert_restores_pending_work(self) -> None:
        from relay_engine.infrastructure.sqlite_backup import backup_database

        source = self.path.parent / "processing.db"
        settings = SqliteSettings(source)
        config = dispatch_config()
        historical = dispatch_snapshot(config)
        newer = dispatch_snapshot(config.model_copy(update={"routes": ()}))
        factory = DispatchFactory()
        registry = Registry()
        registry.register("clients", "fake", factory)
        async with open_routing(settings, registry=registry, clock=lambda: self.now) as original:
            await original.repository.persist_snapshot(historical)
            await original.repository.persist_snapshot(newer)
            commit: BatchCommit[DedupPolicy] = BatchCommit(
                "feed", SourceBatch(events=tuple(
                    SourceEvent(external_id=identifier, content=TextContent(text=identifier))
                    for identifier in ("routed", "still-pending")
                ), has_checkpoint=True, checkpoint={"cursor": "historical"}),
                historical.config_hash, ExternalIdDedup(),
            )
            await original.repository.commit_batch(commit)
            await original.worker.run_once(1)
            async with open_delivery_inbox(
                settings, clock=lambda: self.now, jitter=lambda: 1.0,
            ) as deliveries:
                candidates = await deliveries.list_due_candidates(CandidateQuery(self.now, 10))
                claim, = await deliveries.claim_due(ClaimQuery(
                    self.now, 120_000, 1, (candidates[0].request.delivery_id,),
                ))
                await deliveries.finish_failure(claim, SendError("transient"))
            original_events = rows(source, "SELECT id, status FROM incoming_events ORDER BY id")
            original_deliveries = rows(source, "SELECT id, status FROM deliveries ORDER BY id")
            self.assertIn("pending", {status for _, status in original_events})
            self.assertEqual({status for _, status in original_deliveries}, {"pending", "retry"})
            before = database_dump(source)
            wal = Path(f"{source}-wal")
            self.assertGreater((await asyncio.to_thread(wal.stat)).st_size, 0)

            await backup_database(settings, destination=self.destination)

            self.assertEqual(database_dump(self.destination), before)
            self.assertEqual(database_dump(source), before)
        restored = SqliteSettings(self.destination)
        async with open_routing(
            restored, registry=registry, clock=lambda: self.now + 10_000,
        ) as scope:
            self.assertEqual(await scope.repository.load_snapshot(historical.config_hash),
                             historical)
            self.assertEqual(await scope.repository.load_snapshot(newer.config_hash), newer)
            self.assertEqual(await scope.repository.get_checkpoint("feed"),
                             {"cursor": "historical"})
            self.assertEqual(await scope.worker.run_once(10), 1)
        async with open_delivery(
            restored, config=config, secrets=UnusedSecrets(), registry=registry,
            clock=lambda: self.now + 10_000,
        ) as delivery:
            self.assertEqual(await delivery.dispatcher.run_once(10), 4)
        self.assertEqual(rows(self.destination,
                              "SELECT id, status FROM incoming_events ORDER BY id"),
                         tuple((identifier, "routed") for identifier, _ in original_events))
        final_deliveries = rows(self.destination, "SELECT id, status FROM deliveries ORDER BY id")
        self.assertEqual({status for _, status in final_deliveries}, {"succeeded"})
        final_ids = {identifier for identifier, _ in final_deliveries}
        self.assertTrue({identifier for identifier, _ in original_deliveries} <= final_ids)
        sent_ids = {request.delivery_id for client in factory.clients for request in client.sent}
        self.assertEqual(sent_ids, final_ids)
        self.assertEqual(len(final_ids), 4)
        self.assertEqual(database_dump(source), before)
