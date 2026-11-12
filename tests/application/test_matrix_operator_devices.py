import json

from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_operator_fixture import MatrixOperatorFixture
from tests.infrastructure.matrix_session_fixture import message
from tests.manual.matrix_nio import RoomMessageText


class MatrixOperatorDeviceTests(MatrixOperatorFixture):
    async def test_lists_candidates_when_peer_has_no_local_trust(self) -> None:
        """Given unknown signed peer; When listing via CLI; Then expose it without local trust."""
        await self.provision()
        peer = await self.receiver()
        before = self.trust_rows()
        result = await self.invoke("devices", "--target-id", "room")
        self.assertEqual(result.code, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        candidates = [entry for entry in report["devices"] if entry["device_id"] == "RECEIVER"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["ed25519"], peer.identity_keys["ed25519"])
        self.assertEqual((candidates[0]["pin"], candidates[0]["sdk_trust"]), ("absent", "absent"))
        self.assertEqual(self.trust_rows(), before)
        self.assert_no_sends()

    async def test_preserves_trust_when_either_operator_fingerprint_is_wrong(self) -> None:
        """Given authenticated peer; When either explicit proof mismatches; Then change no trust."""
        await self.provision()
        peer = await self.receiver()
        before = self.trust_rows()
        for field in ("ed25519", "curve25519"):
            keys = peer.identity_keys | {field: "wrong-private-fingerprint-canary"}
            result = await self.invoke(
                "trust", "--target-id", "room", "--user-id", "@receiver:fixture.invalid",
                "--device-id", "RECEIVER", "--ed25519", keys["ed25519"],
                "--curve25519", keys["curve25519"],
            )
            self.assertEqual(result.code, 1)
            self.assertNotIn("wrong-private-fingerprint-canary", result.stdout + result.stderr)
            self.assertEqual(self.trust_rows(), before)

    async def test_decrypts_with_real_peer_when_cli_explicitly_trusts_both_keys(self) -> None:
        """Given provisioned sender; When manual CLI trust succeeds; Then real peer decrypts."""
        await self.provision()
        peer = await self.receiver()
        trusted = await self.trust(peer)
        self.assertEqual(trusted.code, 0, trusted.stdout + trusted.stderr)
        self.assert_no_sends()
        options = MatrixOptions(crypto_store_path=str(self.path), timeout_seconds=3)
        session = NioMatrixSession(options, self.connection,
                                   ssl_context=self.server.client_ssl_context)
        try:
            await session.send_encrypted(message(self.server))
        finally:
            await session.aclose()
        synced = await peer.full_sync()
        event = synced.rooms.join[self.server.room_id].timeline.events[0]
        self.assertIsInstance(event, RoomMessageText)
        assert isinstance(event, RoomMessageText)
        self.assertEqual(event.body, message(self.server).body)

    async def test_untrusts_offline_when_remote_device_has_disappeared(self) -> None:
        """Given trusted local keys and absent remote; When untrusting; Then revoke without HTTP."""
        await self.provision()
        peer = await self.receiver()
        self.assertEqual((await self.trust(peer)).code, 0)
        self.server.device_keys.clear()
        del self.environment["MATRIX_ROOM"]
        before = self.server.request_count
        result = await self.invoke("untrust", "--user-id", "@receiver:fixture.invalid",
                                   "--device-id", "RECEIVER")
        self.assertEqual(result.code, 0, result.stdout + result.stderr)
        with open_matrix_state(self.connection, self.path) as state:
            pin = state.attach_store().read_pin("@receiver:fixture.invalid", "RECEIVER")
            assert pin is not None
            self.assertTrue(pin.revoked)
        self.assertEqual(self.server.request_count, before)
        self.assertEqual(self.trust_rows()[-1][0][-1], 0)
        self.assert_no_sends()

    async def test_succeeds_idempotently_when_untrust_device_is_nonexistent(self) -> None:
        """Given no local peer; When revoking twice; Then succeed without creating peer keys."""
        await self.provision()
        before = self.trust_rows()
        for _ in range(2):
            result = await self.invoke("untrust", "--user-id", "@absent:fixture.invalid",
                                       "--device-id", "ABSENT")
            self.assertEqual(result.code, 0, result.stdout + result.stderr)
        self.assertEqual(self.trust_rows(), before)
