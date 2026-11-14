from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationStart,
    Sas,
    ToDeviceEvent,
)
from tests.infrastructure.matrix_device_fixture import SignedDevice
from tests.infrastructure.matrix_sas_fixture import SasExchangeFixture


class SasLifecycleTests(SasExchangeFixture):
    async def test_rejects_when_bad_commitment_reaches_native_initiator(self) -> None:
        """Given native initiation; When commitment is altered; Then SDK cancels without trust."""
        start = self.client.create_key_verification(self.peer)
        transaction = start.content["transaction_id"]
        assert isinstance(transaction, str)
        local_sas = self.client.key_verifications[transaction]
        event = self.event(start)
        assert isinstance(event, KeyVerificationStart)
        event.sender = self.connection.user_id
        remote = Sas.from_key_verification_start(
            self.peer.user_id, self.peer.id, self.peer.ed25519,
            self.remote.other_olm_device, event,
        )
        accept = remote.accept_verification()
        accept.content["commitment"] = "invalid-commitment"
        self.assertFalse(local_sas.canceled)

        await self.receive(accept)
        await self.receive(remote.share_key())

        self.assertTrue(local_sas.canceled)
        self.assert_untrusted()

    async def test_rejects_when_keys_change_during_fresh_query_await(self) -> None:
        """Given a displayed transaction; When its peer changes during HTTP; Then revalidate."""
        await self.exchange()

        def change() -> None:
            self.peer.keys["curve25519"] = SignedDevice().account.curve25519_key.to_base64()

        self.query_hook = change

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_transaction_is_replaced_during_query_await(self) -> None:
        """Given captured SAS; When another object replaces it during HTTP; Then refuse answer."""
        await self.exchange()

        def change() -> None:
            self.client.key_verifications[self.transaction] = Sas(
                self.connection.user_id, self.connection.device_id,
                self.state.identity.ed25519, self.peer, self.transaction,
            )

        self.query_hook = change

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_signed_curve_changes_after_local_confirmation(self) -> None:
        """Given local confirmation; When fresh signed curve rotates before MAC; Then refuse."""
        await self.exchange()
        await self.confirm()
        self.signed.keys[f"curve25519:{self.peer.id}"] = (
            SignedDevice().account.curve25519_key.to_base64()
        )
        self.signed.resign()

        with self.assertRaises(MatrixSessionError):
            await self.receive(self.remote_mac())

        self.assert_untrusted()

    async def test_rejects_when_signature_is_invalid_before_final_mac(self) -> None:
        """Given local confirmation; When fresh raw JSON has invalid signature; Then refuse."""
        await self.exchange()
        await self.confirm()
        self.signed.resign(SignedDevice().account)

        with self.assertRaises(MatrixSessionError):
            await self.receive(self.remote_mac())

        self.assert_untrusted()

    async def test_rejects_when_confirmation_bypasses_the_displayed_prompt(self) -> None:
        """Given native shared SAS; When the bare confirm method is called; Then require prompt."""
        await self.exchange()

        with self.assertRaises(MatrixSessionError):
            self.client.confirm_key_verification(self.transaction)

        self.assert_untrusted()

    async def test_clears_scope_when_sdk_dispatches_ordinary_callbacks(self) -> None:
        """Given SDK callbacks; When real exchange completes; Then none sees live authorization."""
        active: list[bool] = []

        def callback(event: ToDeviceEvent) -> None:
            issuer = self.store._sas_issuer
            assert issuer is not None
            active.append(issuer.active)

        self.client.add_to_device_callback(callback, ToDeviceEvent)

        await self.exchange()
        await self.confirm()
        await self.receive(self.remote_mac())

        self.assertEqual(active, [False, False, False])
        self.assertGreaterEqual(self.queries, 5)
        self.assert_reopened()

    async def test_rejects_when_scope_is_reentered_during_native_callback(self) -> None:
        """Given a final native MAC callback; When another scope is entered; Then refuse it."""
        await self.exchange()
        await self.confirm()
        issuer = self.store._sas_issuer
        assert issuer is not None
        def reenter() -> None:
            with issuer.scope(self.transaction, (self.prompt.peer,), operation="mac"):
                self.fail("reentrant scope entered")

        with (
            patch.object(self.store, "verify_device", lambda device: reenter()),
            self.assertRaises(MatrixSessionError),
        ):
            await self.receive(self.remote_mac())

        self.assertFalse(issuer.active)
        self.assert_untrusted()
