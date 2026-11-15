from dataclasses import replace

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationAccept,
    KeyVerificationKey,
    Sas,
    ToDeviceMessage,
)
from relay_engine.infrastructure.matrix_sas_proof import SasPrompt
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.infrastructure.test_matrix_sas_initiator import SasInitiatorFixture


class SasRetirementFixture(SasInitiatorFixture):
    async def start_candidate(self) -> None:
        self.start = await self.client.initiate_sas(self.expected_peer)
        transaction = self.start.content["transaction_id"]
        assert isinstance(transaction, str)
        self.transaction = transaction
        self.sas = self.client.key_verifications[transaction]
        self.issuer = self.client._issuer()
        self.proof = self.issuer._transactions[transaction]
        olm = self.client.olm
        assert olm is not None
        self.outgoing = olm.outgoing_to_device_messages
        self.unrelated = ToDeviceMessage("m.key.verification.key", "@other:fixture.invalid",
                                         "OTHER", {"transaction_id": "unrelated", "key": "key"})
        self.outgoing.append(self.unrelated)

    def assert_retirement_rejected(self, candidate: Sas | None = None) -> None:
        native_entries = tuple(self.client.key_verifications.items())
        proof_entries = tuple(self.issuer._transactions.items())
        before = (self.sas.state, self.sas.cancel_code, self.proof.prompt,
                  self.proof.affirmative, self.proof.consumed)
        outgoing = tuple(self.outgoing)

        with self.assertRaises(MatrixSessionError):
            self.issuer.retire_unconfirmed_initiator(
                self.sas if candidate is None else candidate, (self.expected_peer,),
            )

        self.assertEqual(tuple(self.client.key_verifications.items()), native_entries)
        self.assertEqual(tuple(self.issuer._transactions.items()), proof_entries)
        self.assertEqual((self.sas.state, self.sas.cancel_code, self.proof.prompt,
                          self.proof.affirmative, self.proof.consumed), before)
        self.assertEqual(tuple(self.outgoing), outgoing)
        self.assert_untrusted()


class SasRetirementTests(SasRetirementFixture):
    async def test_requires_new_proof_when_retired_flow_receives_real_native_start(self) -> None:
        """Given retired initiation; When native fromStart runs; Then require new proof."""
        await self.start_candidate()
        old_native, old_proof = self.sas, self.proof
        self.remote = Sas(self.peer.user_id, self.peer.id, self.peer.ed25519,
                          self.remote.other_olm_device, transaction_id=self.transaction)
        stale = SasPrompt(self.transaction, 1, self.expected_peer, ())

        self.issuer.retire_unconfirmed_initiator(old_native, (self.expected_peer,))
        self.assertTrue(old_proof.consumed)
        self.assertFalse(old_native.canceled)
        self.assertEqual(self.outgoing, [self.unrelated])
        self.assert_untrusted()
        await self.receive(self.remote.start_verification())

        self.sas = self.client.key_verifications[self.transaction]
        new_proof = self.issuer._transactions[self.transaction]
        self.assertIsNot(self.sas, old_native)
        self.assertIsNot(new_proof, old_proof)
        self.assertIs(new_proof.sas, self.sas)
        self.assertFalse(self.sas.we_started_it)
        self.assertIsNone(new_proof.prompt)
        self.assertFalse(new_proof.affirmative)
        self.assertFalse(new_proof.consumed)
        self.assertEqual(self.outgoing, [self.unrelated])
        with self.assertRaises(MatrixSessionError):
            self.issuer.capture(self.transaction, (self.expected_peer,))
        accept = self.event(self.sas.accept_verification())
        assert isinstance(accept, KeyVerificationAccept)
        accept.sender = self.connection.user_id
        self.remote.receive_accept_event(accept)
        await self.receive(self.remote.share_key())
        key = self.event(self.sas.share_key())
        assert isinstance(key, KeyVerificationKey)
        key.sender = self.connection.user_id
        self.remote.receive_key_event(key)
        self.assertEqual(self.sas.get_emoji(), self.remote.get_emoji())
        self.assertEqual(self.sas.chosen_mac_method, "hkdf-hmac-sha256.v2")
        await self.receive(self.remote_mac())
        self.assert_untrusted()
        with self.assertRaises(MatrixSessionError):
            await self.client.confirm_sas(stale)
        self.prompt = await self.client.sas_prompt(self.transaction)
        with self.assertRaises(MatrixSessionError):
            await self.client.confirm_sas(replace(self.prompt))
        self.assert_untrusted()
        await self.confirm()

        self.assertTrue(self.sas.verified)
        self.assertTrue(self.remote.verified)
        self.assertIs(self.outgoing[0], self.unrelated)
        self.assertNotIn("m.key.verification.cancel", [message.type for message in self.outgoing])
        self.assertFalse(old_native.canceled)
        self.assert_reopened()

    async def test_preserves_other_entries_when_retiring_the_only_live_exact_peer(self) -> None:
        """Given canceled or other-peer entries; When retiring; Then remove only owner."""
        await self.start_candidate()
        canceled = Sas(self.connection.user_id, self.connection.device_id,
                       self.state.identity.ed25519, self.peer, "canceled")
        canceled.cancel()
        other = Sas(self.connection.user_id, self.connection.device_id,
                    self.state.identity.ed25519,
                    OlmDevice(self.peer.user_id, "OTHER", self.peer.keys.copy()), "other")
        self.client.key_verifications.update({"canceled": canceled, "other": other})

        self.issuer.retire_unconfirmed_initiator(self.sas, (self.expected_peer,))

        self.assertEqual(self.client.key_verifications, {"canceled": canceled, "other": other})
        self.assertEqual(self.issuer._transactions, {})
        self.assertTrue(self.proof.consumed)
        self.assertFalse(self.sas.canceled)
        self.assertFalse(other.canceled)
        self.assertEqual(self.outgoing, [self.unrelated])
        self.assert_untrusted()

    async def test_preserves_proof_when_capture_is_duplicated_without_retirement(self) -> None:
        """Given captured Start-only initiation; When capture repeats; Then ordinary reuse fails."""
        await self.start_candidate()

        with self.assertRaises(MatrixSessionError):
            self.issuer.capture(self.transaction, (self.expected_peer,))

        self.assertIs(self.issuer._transactions[self.transaction], self.proof)
        self.assertIs(self.client.key_verifications[self.transaction], self.sas)
        self.assertFalse(self.proof.consumed)
        self.assertFalse(self.sas.canceled)

    async def test_preserves_trust_when_completed_native_proof_cannot_retire(self) -> None:
        """Given completed trust; When retiring; Then retain proof and durable pin."""
        await self.start_candidate()
        await self.exchange_as_initiator(self.start)
        self.prompt = await self.client.sas_prompt(self.transaction)
        await self.confirm()
        await self.receive(self.remote_mac())
        self.assertTrue(self.proof.consumed)
        outgoing = tuple(self.outgoing)

        with self.assertRaises(MatrixSessionError):
            self.issuer.retire_unconfirmed_initiator(self.sas, (self.expected_peer,))

        self.assertIs(self.issuer._transactions[self.transaction], self.proof)
        self.assertIs(self.client.key_verifications[self.transaction], self.sas)
        self.assertTrue(self.proof.consumed)
        self.assertTrue(self.sas.verified)
        self.assertEqual(tuple(self.outgoing), outgoing)
        self.assert_reopened()
