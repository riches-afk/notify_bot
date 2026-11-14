from datetime import timedelta

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_sas_api import ToDeviceMessage
from tests.infrastructure.matrix_sas_fixture import SasExchangeFixture


class SasFailureTests(SasExchangeFixture):
    async def test_stays_untrusted_when_local_confirmation_is_missing(self) -> None:
        """Given exchanged keys; When only the peer confirms; Then no pin or trust exists."""
        await self.exchange()

        await self.receive(self.remote_mac())

        self.assertFalse(self.sas.verified)
        self.assert_untrusted()

    async def test_rejects_when_sdk_acceptance_has_no_prompt_decision(self) -> None:
        """Given no local prompt answer; When SDK acceptance precedes MAC; Then proof is refused."""
        await self.exchange()
        self.sas.accept_sas()

        with self.assertRaises(MatrixSessionError):
            await self.receive(self.remote_mac())

        self.assert_untrusted()

    async def test_rejects_when_sas_keys_are_incomplete(self) -> None:
        """Given only a real start; When asking to display SAS; Then incomplete SAS cannot pin."""
        await self.receive(self.remote.start_verification())

        with self.assertRaises(MatrixSessionError):
            await self.client.sas_prompt(self.transaction)

        self.assert_untrusted()

    async def test_rejects_when_mac_is_invalid(self) -> None:
        """Given an affirmative prompt answer; When the MAC is altered; Then trust stays absent."""
        await self.exchange()
        await self.confirm()
        mac = self.remote_mac()
        mac.content["keys"] = "invalid-mac"

        await self.receive(mac)

        self.assertTrue(self.sas.canceled)
        self.assert_untrusted()

    async def test_rejects_when_mac_authenticates_no_expected_device(self) -> None:
        """Given real SAS and a valid empty MAC; When SDK reports verified; Then require peer ID."""
        await self.exchange()
        await self.confirm()
        self.remote.accept_sas()
        established = self.remote.established_sas
        assert established is not None
        info = (f"MATRIX_KEY_VERIFICATION_MAC{self.peer.user_id}{self.peer.id}"
                f"{self.connection.user_id}{self.connection.device_id}{self.transaction}")
        empty = ToDeviceMessage("m.key.verification.mac", self.connection.user_id,
                                self.connection.device_id, {
            "transaction_id": self.transaction, "mac": {},
            "keys": established.calculate_mac("", info + "KEY_IDS"),
        })

        with self.assertRaises(MatrixSessionError):
            await self.receive(empty)

        self.assertTrue(self.sas.verified)
        self.assertEqual(self.sas.verified_devices, [])
        self.assert_untrusted()

    async def test_rejects_when_user_rejects_the_sas(self) -> None:
        """Given displayed native emoji; When the user rejects; Then a later MAC cannot pin."""
        await self.exchange()
        self.sas.reject_sas()

        with self.assertRaises(MatrixSessionError):
            await self.receive(self.remote_mac())

        self.assert_untrusted()

    async def test_rejects_when_peer_cancels_the_transaction(self) -> None:
        """Given an affirmative local decision; When peer cancels; Then later MAC is refused."""
        await self.exchange()
        await self.confirm()
        mac = self.remote_mac()
        self.remote.cancel()
        await self.receive(self.remote.get_cancellation())

        with self.assertRaises(MatrixSessionError):
            await self.receive(mac)

        self.assert_untrusted()

    async def test_rejects_when_timeout_precedes_mac_transition(self) -> None:
        """Given locally confirmed SAS; When its age expires before MAC; Then never mask timeout."""
        await self.exchange()
        await self.confirm()
        self.sas.creation_time -= timedelta(minutes=6)

        with self.assertRaises(MatrixSessionError):
            await self.receive(self.remote_mac())

        self.assertTrue(self.sas.canceled)
        self.assert_untrusted()

    async def test_rejects_when_mac_claims_another_transaction(self) -> None:
        """Given a locally confirmed exchange; When MAC names another transaction; Then refuse."""
        await self.exchange()
        await self.confirm()
        mac = self.remote_mac()
        mac.content["transaction_id"] = "unrelated-transaction"

        with self.assertRaises(MatrixSessionError):
            await self.receive(mac)

        self.assert_untrusted()

    async def test_rejects_when_mac_sender_is_another_user(self) -> None:
        """Given local acceptance; When MAC claims another sender; Then no trust is granted."""
        await self.exchange()
        await self.confirm()
        mac = self.remote_mac()

        with self.assertRaises(MatrixSessionError):
            await self.receive(mac, sender="@unrelated:fixture.invalid")

        self.assert_untrusted()
