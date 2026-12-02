import asyncio
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.matrix_store_api import OlmAccount
from tests.application.matrix_operator_fixture import CliResult
from tests.infrastructure.matrix_provision_fixture import MatrixProvisionBackendFixture


class MatrixOperatorLocalDeadlineTests(MatrixProvisionBackendFixture):
    async def asyncSetUp(self) -> None:
        self.descriptors = frozenset(await asyncio.to_thread(os.listdir, "/proc/self/fd"))
        self.addAsyncCleanup(self.assert_cleanup)
        await super().asyncSetUp()

    async def assert_cleanup(self) -> None:
        self.assertTrue(self.server.closed)
        self.assertEqual(self.server.active_handlers, 0)
        self.assertFalse(self.root.exists())
        children = Path(f"/proc/self/task/{os.getpid()}/children")
        self.assertEqual((await asyncio.to_thread(children.read_text)).strip(), "")
        descriptors = await asyncio.to_thread(os.listdir, "/proc/self/fd")
        self.assertEqual(frozenset(descriptors), self.descriptors)

    def account(self) -> OlmAccount:
        with closing(sqlite3.connect(
            f"{(self.path / 'crypto.db').as_uri()}?mode=ro", uri=True,
        )) as database:
            database.execute("PRAGMA query_only=ON")
            raw, shared = database.execute("SELECT account,shared FROM accounts").fetchone()
        return OlmAccount.from_pickle(raw, self.connection.pickle_key, bool(shared))

    async def delayed_provision(self) -> CliResult:
        loop = asyncio.get_running_loop()
        accepted: asyncio.Future[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = (
            loop.create_future()
        )

        def connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            accepted.set_result((reader, writer))

        async with await asyncio.start_server(connect, "127.0.0.1", 0) as server:
            self.environment["MATRIX_LOCAL_GATE_PORT"] = str(server.sockets[0].getsockname()[1])
            task = asyncio.create_task(self.invoke_backend(gated=True))
            writer: asyncio.StreamWriter | None = None
            timer: asyncio.TimerHandle | None = None
            try:
                # Cover invoke's 15-second cap plus five seconds for startup/cleanup observation.
                async with asyncio.timeout(20):
                    reader, writer = await accepted
                    self.assertEqual(await reader.readline(), b"S\n")
                    account = self.account()
                    self.before = account.identity_keys
                    self.assertFalse(account.shared)
                    self.inode = (self.path / "crypto.db").stat().st_ino
                    self.assertEqual([entry.kind for entry in self.server.records],
                                     ["whoami", "query"])
                    with self.assertRaises(MatrixStorageError), open_matrix_root(
                        self.layout, exclusive=True,
                    ):
                        self.fail("maintenance entered during unfinished local creation")
                    timer = loop.call_later(2.25, writer.write, b"R")
                    released = (await reader.readline()).decode("ascii").split()
                    self.assertEqual(released[0], "R")
                    self.assertGreaterEqual(float(released[1]), 2)
                    self.assertEqual(await reader.readline(), b"H\n")
                    self.assertEqual(await reader.readline(), b"C\n")
                    self.assertFalse(task.done())
                    with self.assertRaises(MatrixSessionError):
                        open_matrix_state(self.connection, self.path)
                    with self.assertRaises(MatrixStorageError), open_matrix_root(
                        self.layout, exclusive=True,
                    ):
                        self.fail("maintenance entered before physical crypto close")
                    writer.write(b"R")
                    await writer.drain()
                    self.assertEqual(await reader.readline(), b"F\n")
                    result = await asyncio.shield(task)
            finally:
                if timer is not None:
                    timer.cancel()
                if writer is not None:
                    if not task.done():
                        writer.write(b"RR")
                        await writer.drain()
                    try:
                        await task
                    finally:
                        writer.close()
                        await writer.wait_closed()
                else:
                    await task
        self.assertEqual(self.local_keys(), (self.before["ed25519"], self.before["curve25519"]))
        self.assertEqual((self.path / "crypto.db").stat().st_ino, self.inode)
        self.assertEqual(self.server.active_handlers, 0)
        self.assert_no_sends()
        return result

    async def test_publishes_identity_when_local_creation_outlasts_short_budget(self) -> None:
        """Given valid slow local work; When using the functional fixture; Then publish its keys."""
        result = await self.delayed_provision()
        self.assertEqual(result.code, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report["ed25519"], report["curve25519"], report["state"]),
                         (self.before["ed25519"], self.before["curve25519"], "shared"))
        remote = self.server.device_keys[(self.identity.user_id, self.identity.device_id)]
        self.assertEqual((remote.keys["ed25519:SENDER"], remote.keys["curve25519:SENDER"]),
                         (self.before["ed25519"], self.before["curve25519"]))
        self.assertTrue(self.account().shared)

    async def test_preserves_identity_when_explicit_short_budget_expires(self) -> None:
        """Given slow work; When explicitly time limited; Then drain and resume the same keys."""
        self.settings = replace(self.settings, options=self.settings.options.model_copy(update={
            "timeout_seconds": 2,
        }))
        result = await self.delayed_provision()
        self.assertEqual(result.code, 1)
        self.assertEqual(json.loads(result.stdout), {"result": "failed", "category": "transient"})
        self.assertEqual(result.stderr, "")
        self.assertEqual(self.server.device_keys, {})
        self.assertNotIn("upload", [entry.kind for entry in self.server.records])
        self.assertFalse(self.account().shared)
        resumed = await self.invoke_backend(resume=True)
        self.assertEqual(resumed.code, 0, resumed.stdout + resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)["state"], "shared")
        self.assertEqual(self.local_keys(), (self.before["ed25519"], self.before["curve25519"]))
        self.assertEqual((self.path / "crypto.db").stat().st_ino, self.inode)
        remote = self.server.device_keys[(self.identity.user_id, self.identity.device_id)]
        self.assertEqual((remote.keys["ed25519:SENDER"], remote.keys["curve25519:SENDER"]),
                         (self.before["ed25519"], self.before["curve25519"]))
        self.assertTrue(self.account().shared)
        self.assert_no_sends()
