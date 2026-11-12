import sqlite3
from contextlib import closing
from unittest.mock import patch

from aiohttp import web

from relay_engine.infrastructure.matrix_api import Olm
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store import GuardedMatrixStore
from relay_engine.infrastructure.matrix_store_api import OlmAccount, OlmDevice
from tests.infrastructure.matrix_session_crypto_fixture import malformed_one_time_key
from tests.infrastructure.matrix_session_wire_fixture import MatrixSessionFixture
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_state import MatrixFault, MatrixIdentity
from tests.manual.matrix_wire import KeyClaim, KeyUpload


class MatrixKeySharingTests(MatrixSessionFixture):
    async def test_persists_generated_account_keys_when_upload_enters_http(self) -> None:
        """Given unshared keys; When upload enters HTTP; Then generated OTKs are durable."""
        original = self.server.keys.upload
        observed: list[bool] = []

        async def upload(request: web.Request, identity: MatrixIdentity) -> web.Response:
            payload = KeyUpload.model_validate_json(await request.read())
            with closing(sqlite3.connect(self.path / "crypto.db")) as database:
                raw = database.execute("SELECT account FROM accounts").fetchone()[0]
            account = OlmAccount.from_pickle(raw, self.connection.pickle_key)
            uploaded = {key_id.removeprefix("signed_curve25519:"): key.key
                        for key_id, key in payload.one_time_keys.items()}
            observed.append(bool(uploaded) and account.one_time_keys["curve25519"] == uploaded)
            return await original(request, identity)

        with patch.object(self.server.keys, "upload", upload):
            await self.send()
        self.assertEqual(observed, [True])

    async def test_persists_olm_and_local_inbound_copy_when_key_share_enters_http(self) -> None:
        """Given group key egress; When HTTP starts; Then Olm and the local inbound copy exist."""
        original = self.server.events.to_device
        counts: list[tuple[int, int]] = []

        async def to_device(request: web.Request, identity: MatrixIdentity) -> web.Response:
            with closing(sqlite3.connect(self.path / "crypto.db")) as database:
                olm_count = database.execute("SELECT count(*) FROM olmsessions").fetchone()[0]
                inbound_count = database.execute(
                    "SELECT count(*) FROM megolminboundsessions",
                ).fetchone()[0]
                counts.append((olm_count, inbound_count))
            return await original(request, identity)

        with patch.object(self.server.events, "to_device", to_device):
            await self.send()
        self.assertEqual(counts, [(1, 1)])

    async def test_blocks_with_typed_error_when_native_one_time_key_is_malformed(self) -> None:
        """Given a valid signature over a malformed native key; When claiming; Then fail typed."""
        pair = (self.receiver_id.user_id, self.receiver_id.device_id)
        keys = self.server.one_time_keys[pair]
        keys[next(iter(keys))] = malformed_one_time_key(self.receiver_id, self.root / "receiver")
        await self.assert_blocked()

    async def test_blocks_with_typed_error_when_claim_contains_an_extra_empty_device(self) -> None:
        """Given an unsolicited empty OTK map; When claiming; Then reject before SDK processing."""
        async def claim(request: web.Request) -> web.Response:
            payload = KeyClaim.model_validate_json(await request.read())
            user = next(iter(payload.one_time_keys))
            device = next(iter(payload.one_time_keys[user]))
            key_id, key = next(iter(self.server.one_time_keys[(user, device)].items()))
            return web.json_response({"one_time_keys": {user: {
                device: {key_id: key.model_dump()}, "EXTRA": {},
            }}, "failures": {}})

        with patch.object(self.server.keys, "claim", claim):
            await self.assert_blocked()

    async def test_blocks_when_signed_one_time_key_is_tampered(self) -> None:
        """Given a bad OTK signature; When claiming; Then no group material or message is sent."""
        pair = (self.receiver_id.user_id, self.receiver_id.device_id)
        keys = self.server.one_time_keys[pair]
        key_id = next(iter(keys))
        key = keys[key_id]
        keys[key_id] = key.model_copy(update={"signatures": {
            self.receiver_id.user_id: {f"ed25519:{self.receiver_id.device_id}": "invalid"},
        }})
        await self.assert_blocked()
        self.assertNotIn("to_device", [record.kind for record in self.server.records])

    async def test_blocks_when_one_time_keys_are_unavailable(self) -> None:
        """Given no usable Olm session or OTK; When claiming; Then no room ciphertext is sent."""
        self.server.one_time_keys[(self.receiver_id.user_id, self.receiver_id.device_id)].clear()
        await self.assert_blocked()
        self.assertNotIn("to_device", [record.kind for record in self.server.records])

    async def test_blocks_when_key_share_ack_fails(self) -> None:
        """Given failed encrypted key egress; When sharing; Then sending cannot continue."""
        self.server.faults["to_device"] = MatrixFault(status=500)
        await self.assert_blocked()
        self.assertEqual(len([r for r in self.server.records if r.kind == "to_device"]), 1)

    async def test_blocks_when_only_a_subset_of_key_shares_is_acknowledged(self) -> None:
        """Given two wire chunks; When the second fails; Then partial coverage cannot send."""
        identity = self.server.provision("second", "SECOND")
        async with matrix_peer(self.server, identity, self.root / "second") as peer:
            with open_matrix_state(self.connection, self.path) as state:
                state.attach_store().pin_device(OlmDevice(
                    identity.user_id, identity.device_id, peer.identity_keys,
                ))
            original = self.server.events.to_device
            count = 0

            async def to_device(request: web.Request, sender: MatrixIdentity) -> web.Response:
                nonlocal count
                count += 1
                if count == 2:
                    return web.json_response({"errcode": "M_UNKNOWN"}, status=500)
                return await original(request, sender)

            with (
                patch.object(Olm, "_maxToDeviceMessagesPerRequest", 1),
                patch.object(self.server.events, "to_device", to_device),
            ):
                await self.assert_blocked()
            self.assertEqual(count, 2)
            self.assertEqual(len(self.server.to_device), 1)

    async def test_preserves_fault_without_egress_when_olm_session_save_fails(self) -> None:
        """Given a physical ratchet-save fault; When claiming; Then fail before encrypted egress."""
        failure = sqlite3.OperationalError("private ratchet failure")
        with (
            patch.object(GuardedMatrixStore, "save_session", side_effect=failure),
            self.assertRaises(sqlite3.OperationalError) as raised,
        ):
            await self.send()
        self.assertIs(raised.exception, failure)
        self.assertNotIn("to_device", [record.kind for record in self.server.records])
        self.assertNotIn("room_send", [record.kind for record in self.server.records])
