from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.infrastructure.matrix_session_crypto_fixture import changed_curve_keys
from tests.infrastructure.matrix_session_wire_fixture import MatrixSessionFixture
from tests.manual.matrix_peer import matrix_peer


class MatrixSessionDeviceTests(MatrixSessionFixture):
    async def test_blocks_when_unknown_device_is_joined(self) -> None:
        """Given a signed but unpinned peer; When sending; Then no sharing or room write occurs."""
        identity = self.server.provision("unknown", "UNKNOWN")
        async with matrix_peer(self.server, identity, self.root / "unknown"):
            self.server.records.clear()
            await self.assert_blocked()
        self.assertNotIn("to_device", [record.kind for record in self.server.records])

    async def test_blocks_when_a_new_device_appears_after_success(self) -> None:
        """Given prior success and a new peer device; When retrying; Then fresh queries deny it."""
        await self.send()
        identity = self.server.provision("receiver", "NEW")
        async with matrix_peer(self.server, identity, self.root / "new"):
            before = self.server.timeline_count
            self.server.records.clear()
            with self.assertRaises(MatrixSessionError):
                await self.send("second")
            self.assertEqual(self.server.timeline_count, before)
            self.assertNotIn("to_device", [record.kind for record in self.server.records])

    async def test_blocks_when_signed_ed25519_identity_changes(self) -> None:
        """Given correctly signed replacement keys; When sending; Then the old pin blocks them."""
        async with matrix_peer(self.server, self.receiver_id, self.root / "replacement"):
            self.server.records.clear()
            await self.assert_blocked()
        self.assertNotIn("to_device", [record.kind for record in self.server.records])

    async def test_blocks_when_signed_curve25519_identity_changes(self) -> None:
        """Given valid signatures with a changed curve key; When sending; Then dual pins deny it."""
        pair = (self.receiver_id.user_id, self.receiver_id.device_id)
        original = self.server.device_keys[pair]
        self.server.device_keys[pair] = changed_curve_keys(original, self.root / "receiver")
        await self.assert_blocked()

    async def test_blocks_when_sdk_device_is_deleted(self) -> None:
        """Given a deleted cached device with a valid pin; When sending; Then it is not usable."""
        with open_matrix_state(self.connection, self.path) as state:
            device = self.receiver_device()
            device.deleted = True
            state.attach_store().save_device_keys({device.user_id: {device.id: device}})
        await self.assert_blocked()

    async def test_blocks_when_cross_user_device_id_matches_sender(self) -> None:
        """Given an SDK-skipped ID collision; When sharing; Then incomplete coverage blocks send."""
        identity = self.server.provision("collision", self.connection.device_id)
        async with matrix_peer(self.server, identity, self.root / "collision") as receiver:
            with open_matrix_state(self.connection, self.path) as state:
                state.attach_store().pin_device(OlmDevice(
                    identity.user_id, identity.device_id, receiver.identity_keys,
                ))
            await self.assert_blocked()
