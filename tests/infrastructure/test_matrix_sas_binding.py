from dataclasses import replace
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_sas_api import Sas
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.infrastructure.matrix_device_fixture import SignedDevice
from tests.infrastructure.matrix_sas_fixture import SasExchangeFixture


class SasBindingTests(SasExchangeFixture):
    async def test_rejects_when_a_new_prompt_replaces_the_display_generation(self) -> None:
        """Given two displayed generations; When answering the older prompt; Then refuse trust."""
        await self.exchange()
        await self.client.sas_prompt(self.transaction)

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_a_prompt_is_reconstructed(self) -> None:
        """Given a live prompt; When a copy claims an answer; Then require issued identity."""
        await self.exchange()

        with self.assertRaises(MatrixSessionError):
            await self.client.confirm_sas(replace(self.prompt))

        self.assert_untrusted()

    async def test_rejects_when_native_transaction_is_replaced(self) -> None:
        """Given displayed SAS; When its dictionary entry is replaced; Then answer is stale."""
        await self.exchange()
        self.client.key_verifications[self.transaction] = Sas(
            self.connection.user_id, self.connection.device_id,
            self.state.identity.ed25519, self.peer, self.transaction,
        )

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_captured_peer_ed25519_changes(self) -> None:
        """Given frozen keys; When cached signing key changes; Then fresh SAS refuses."""
        await self.exchange()
        self.peer.keys["ed25519"] = SignedDevice().account.ed25519_key.to_base64()

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_signed_curve25519_rotates_after_display(self) -> None:
        """Given a displayed peer; When freshly signed curve key changes; Then never pin new key."""
        await self.exchange()
        self.signed.keys[f"curve25519:{self.peer.id}"] = (
            SignedDevice().account.curve25519_key.to_base64()
        )
        self.signed.resign()

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_original_signed_json_is_tampered(self) -> None:
        """Given SDK-compatible keys; When raw signed extension changes; Then reject."""
        await self.exchange()
        self.signed.payload["org.example.signed"] = {"tampered": True}

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_cached_peer_is_deleted(self) -> None:
        """Given a displayed peer; When its cache marker is deleted; Then no answer can pin."""
        await self.exchange()
        self.peer.deleted = True

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_sdk_peer_device_changes(self) -> None:
        """Given a bound live transaction; When its peer device ID changes; Then refuse trust."""
        await self.exchange()
        self.sas.other_olm_device = OlmDevice(self.peer.user_id, "OTHER", self.peer.keys.copy())

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_callback_device_differs_from_bound_peer(self) -> None:
        """Given a final MAC; When SDK callbacks with another device; Then no trust survives."""
        await self.exchange()
        await self.confirm()
        other = OlmDevice(self.peer.user_id, "OTHER", self.peer.keys.copy())
        original = self.store.verify_device

        with (
            patch.object(self.store, "verify_device", lambda device: original(other)),
            self.assertRaises(MatrixSessionError),
        ):
            await self.receive(self.remote_mac())

        self.assert_untrusted()

    async def test_rejects_when_local_device_identity_changes(self) -> None:
        """Given a live exchange; When client changes device; Then issuer is invalid."""
        await self.exchange()
        self.client.device_id = "OTHER"

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_store_is_called_outside_native_scope(self) -> None:
        """Given an issuer; When ordinary SDK verification runs; Then active pins required."""
        await self.exchange()

        with self.assertRaises(MatrixSessionError):
            self.store.verify_device(self.peer)

        self.assert_untrusted()
