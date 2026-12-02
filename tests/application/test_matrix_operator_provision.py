import json
from contextlib import ExitStack
from dataclasses import replace
from stat import S_IMODE
from typing import Literal, assert_never
from unittest.mock import patch

from aiohttp import web

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_operator_fixture import MatrixOperatorFixture
from tests.infrastructure.matrix_provision_fixture import MatrixProvisionBackendFixture
from tests.manual.matrix_managed_fixture import write_fixture_ready
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_state import MatrixFault, MatrixIdentity


class MatrixOperatorProvisionTests(MatrixProvisionBackendFixture):
    async def test_publishes_identity_when_explicit_new_provision_is_authorized(self) -> None:
        # Given a fresh backend store; When provisioning; Then persist and publish the same keys.
        report = await self.backend()
        keys = self.local_keys()
        remote = self.server.device_keys[(self.identity.user_id, self.identity.device_id)]
        self.assertEqual(keys, (remote.keys["ed25519:SENDER"], remote.keys["curve25519:SENDER"]))
        self.assertEqual(report.state, "shared")
        self.assertEqual(S_IMODE(self.path.stat().st_mode), 0o700)
        self.assertTrue(all(S_IMODE(path.stat().st_mode) == 0o600 for path in self.path.iterdir()))
        self.assertEqual([record.kind for record in self.server.records],
                         ["whoami", "query", "whoami", "query", "upload"])
        self.assert_no_sends()

    async def test_refuses_local_creation_when_remote_device_already_exists(self) -> None:
        """Given foreign remote keys; When new provisioning; Then refuse without local creation."""
        async with matrix_peer(self.server, self.identity, self.root / "foreign"):
            self.server.records.clear()
            with self.assertRaises(MatrixSessionError) as raised:
                await self.backend()
        self.assertEqual(raised.exception.category, "permanent")
        self.assertFalse(self.path.exists())
        self.assertEqual([record.kind for record in self.server.records], ["whoami", "query"])

    async def test_refuses_creation_when_token_has_wrong_device(self) -> None:
        """Given mismatching whoami; When provisioning; Then make no query or identity."""
        self.settings = replace(
            self.settings, connection=replace(self.connection, device_id="WRONG"),
        )
        with self.assertRaises(MatrixSessionError) as raised:
            await self.backend()
        self.assertEqual(raised.exception.category, "permanent")
        self.assertFalse(self.path.exists())
        self.assertEqual([record.kind for record in self.server.records], ["whoami"])

    async def test_resumes_same_identity_when_upload_ack_is_lost(self) -> None:
        """Given an accepted upload with lost ACK; When resuming; Then reuse durable identity."""
        original = self.server.keys.upload

        async def lose_ack(request: web.Request, identity: MatrixIdentity) -> web.Response:
            await original(request, identity)
            transport = request.transport
            assert transport is not None
            transport.abort()
            return web.Response(status=500)

        with (patch.object(self.server.keys, "upload", lose_ack),
              self.assertRaises(MatrixSessionError) as raised):
            await self.backend()
        self.assertEqual(raised.exception.category, "transient")
        before = self.local_keys()
        inode = (self.path / "crypto.db").stat().st_ino
        resumed = await self.backend(resume=True)
        self.assertEqual(self.local_keys(), before)
        self.assertEqual((self.path / "crypto.db").stat().st_ino, inode)
        self.assertEqual(resumed.state, "shared")
        self.assert_no_sends()

    async def test_preserves_account_when_upload_fails_before_acceptance(self) -> None:
        """Given upload failure; When retrying explicitly with resume; Then preserve local keys."""
        self.server.faults["upload"] = MatrixFault(status=500)
        with self.assertRaises(MatrixSessionError) as raised:
            await self.backend()
        self.assertEqual(raised.exception.category, "transient")
        before = self.local_keys()
        inode = (self.path / "crypto.db").stat().st_ino
        del self.server.faults["upload"]
        result = await self.backend(resume=True)
        self.assertEqual(result.state, "shared")
        self.assertEqual(self.local_keys(), before)
        self.assertEqual((self.path / "crypto.db").stat().st_ino, inode)


class MatrixManagedProvisionTests(MatrixOperatorFixture):

    async def test_refuses_network_when_resume_store_is_missing_partial_or_wrong(self) -> None:
        """Given invalid local resume state; When resuming; Then perform zero HTTP."""
        conditions: tuple[Literal["missing", "partial", "wrong"], ...] = (
            "missing", "partial", "wrong",
        )
        for condition in conditions:
            with self.subTest(condition=condition), ExitStack() as restore:
                database = self.path / "crypto.db"
                match condition:
                    case "missing":
                        saved = self.root / "saved-crypto.db"
                        database.rename(saved)
                        restore.callback(saved.rename, database)
                    case "partial":
                        saved = self.root / "saved-crypto.db"
                        database.rename(saved)
                        restore.callback(saved.rename, database)
                        database.touch(mode=0o600)
                        restore.callback(database.unlink)
                    case "wrong":
                        write_fixture_ready(self.layout, self.ready.model_copy(update={
                            "pickle_key": "wrong-private-pickle-key-" * 2,
                        }))
                        restore.callback(write_fixture_ready, self.layout, self.ready)
                    case unreachable:
                        assert_never(unreachable)
                result = await self.invoke("provision", "--target-id", "room", "--resume")
                self.assertEqual(result.code, 1, result.stderr)
                self.assertEqual(self.server.request_count, 0)

    async def test_requires_manual_recovery_when_shared_remote_identity_is_missing(self) -> None:
        """Given shared identity missing remotely; When resuming; Then never republish keys."""
        await self.provision()
        self.server.device_keys.clear()
        self.server.records.clear()
        result = await self.invoke("provision", "--target-id", "room", "--resume")
        self.assertEqual(result.code, 1)
        self.assertNotIn("upload", [record.kind for record in self.server.records])

    async def test_inspects_offline_when_no_room_secret_is_available(self) -> None:
        """Given local identity and no room; When inspecting; Then read safe public fields."""
        await self.provision()
        before = self.server.request_count
        del self.environment["MATRIX_ROOM"]
        result = await self.invoke("inspect")
        self.assertEqual(result.code, 0, result.stderr)
        self.assertEqual(set(json.loads(result.stdout)),
                         {"user_id", "device_id", "ed25519", "curve25519", "state"})
        self.assertEqual(self.server.request_count, before)

    async def test_refuses_offline_inspection_when_state_is_owned(self) -> None:
        """Given concurrent state owner; When inspecting; Then fail safely without HTTP."""
        await self.provision()
        before = self.server.request_count
        with open_matrix_state(self.connection, self.path):
            result = await self.invoke("inspect")
        self.assertEqual(result.code, 1)
        self.assertEqual(self.server.request_count, before)
