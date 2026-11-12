import json

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.matrix_api import Api
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_store_api import OlmAccount
from tests.application.matrix_operator_fixture import MatrixOperatorFixture
from tests.infrastructure.matrix_session_crypto_fixture import changed_curve_keys
from tests.infrastructure.matrix_session_fixture import message
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_state import MatrixFault


class MatrixOperatorRotationTests(MatrixOperatorFixture):
    async def test_rejects_active_pin_when_either_remote_key_rotates(self) -> None:
        """Given active pin; When either signed key rotates; Then refuse without SQL changes."""
        await self.provision()
        peer = await self.receiver()
        self.assertEqual((await self.trust(peer)).code, 0)
        original = self.server.device_keys[("@receiver:fixture.invalid", "RECEIVER")]
        signer = OlmAccount()
        ed_changed = original.model_copy(update={"keys": original.keys | {
            "ed25519:RECEIVER": signer.identity_keys["ed25519"],
        }})
        signed = Api.to_canonical_json(ed_changed.model_dump(exclude={"signatures"}))
        signature = signer.sign(signed)
        ed_changed = ed_changed.model_copy(update={"signatures": {
            original.user_id: {"ed25519:RECEIVER": signature},
        }})
        replacements = (ed_changed, changed_curve_keys(original, self.root / "receiver"))
        before = self.trust_rows()
        for replacement in replacements:
            self.server.device_keys[(original.user_id, original.device_id)] = replacement
            result = await self.invoke(
                "trust", "--target-id", "room", "--user-id", original.user_id,
                "--device-id", original.device_id,
                "--ed25519", replacement.keys["ed25519:RECEIVER"],
                "--curve25519", replacement.keys["curve25519:RECEIVER"],
            )
            self.assertEqual(result.code, 1, result.stdout + result.stderr)
            self.assertEqual(self.trust_rows(), before)
            listed = await self.invoke("devices", "--target-id", "room")
            self.assertEqual(listed.code, 0, listed.stdout + listed.stderr)
            candidate = next(entry for entry in json.loads(listed.stdout)["devices"]
                             if entry["device_id"] == "RECEIVER")
            self.assertEqual((candidate["pin"], candidate["authorized"]), ("changed", False))
            self.assertEqual(self.trust_rows(), before)
        self.assert_no_sends()

    async def test_restores_decryption_when_rotated_peer_is_untrusted_then_reproved(self) -> None:
        """Given rotated peer; When offline revoke then fresh dual proof; Then new peer decrypts."""
        await self.provision()
        first = await self.receiver()
        self.assertEqual((await self.trust(first)).code, 0)
        replacement = await self.receiver("-replacement")
        self.assertNotEqual(first.identity_keys, replacement.identity_keys)
        self.assertEqual((await self.trust(replacement)).code, 1)
        self.server.faults["whoami"] = MatrixFault(status=500)
        before = self.server.request_count
        revoked = await self.invoke("untrust", "--user-id", "@receiver:fixture.invalid",
                                    "--device-id", "RECEIVER")
        self.assertEqual(revoked.code, 0, revoked.stdout + revoked.stderr)
        self.assertEqual(self.server.request_count, before)
        del self.server.faults["whoami"]
        trusted = await self.trust(replacement)
        self.assertEqual(trusted.code, 0, trusted.stdout + trusted.stderr)
        self.assert_no_sends()
        options = MatrixOptions(crypto_store_path=str(self.path), timeout_seconds=3)
        session = NioMatrixSession(options, self.connection,
                                   ssl_context=self.server.client_ssl_context)
        try:
            await session.send_encrypted(message(self.server, "after-rotation"))
        finally:
            await session.aclose()
        synced = await replacement.full_sync()
        event = synced.rooms.join[self.server.room_id].timeline.events[0]
        self.assertIsInstance(event, RoomMessageText)
        assert isinstance(event, RoomMessageText)
        self.assertEqual(event.body, message(self.server).body)

    async def test_blocks_runtime_when_cli_untrust_revokes_an_active_peer(self) -> None:
        """Given revoked CLI trust; When runtime sends; Then no group key or room data is sent."""
        await self.provision()
        peer = await self.receiver()
        self.assertEqual((await self.trust(peer)).code, 0)
        self.assertEqual((await self.invoke("untrust", "--user-id", "@receiver:fixture.invalid",
                                          "--device-id", "RECEIVER")).code, 0)
        options = MatrixOptions(crypto_store_path=str(self.path), timeout_seconds=3)
        session = NioMatrixSession(options, self.connection,
                                   ssl_context=self.server.client_ssl_context)
        try:
            with self.assertRaises(MatrixSessionError):
                await session.send_encrypted(message(self.server))
        finally:
            await session.aclose()
        self.assert_no_sends()
