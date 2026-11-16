from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_sas_api import KeyVerificationStart, Sas
from relay_engine.infrastructure.matrix_sas_proof import SasPrompt
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.infrastructure.test_matrix_sas_retirement import SasRetirementFixture


class SasRetirementGuardTests(SasRetirementFixture):
    async def test_rejects_retirement_when_native_accept_was_received(self) -> None:
        """Given a captured initiator; When real Accept advances native state; Then preserve it."""
        await self.start_candidate()
        event = self.event(self.start)
        assert isinstance(event, KeyVerificationStart)
        event.sender = self.connection.user_id
        responder = Sas.from_key_verification_start(
            self.peer.user_id, self.peer.id, self.peer.ed25519,
            self.remote.other_olm_device, event,
        )
        await self.receive(responder.accept_verification())

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_native_key_was_received(self) -> None:
        """Given a captured initiator; When native keys establish SAS; Then preserve proof."""
        await self.start_candidate()
        await self.exchange_as_initiator(self.start)

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_native_mac_was_received(self) -> None:
        """Given a captured initiator; When native MAC authenticates peer; Then preserve proof."""
        await self.start_candidate()
        await self.exchange_as_initiator(self.start)
        await self.receive(self.remote_mac())

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_a_real_prompt_was_issued(self) -> None:
        """Given exchanged native keys; When a prompt is issued; Then its proof cannot retire."""
        await self.start_candidate()
        await self.exchange_as_initiator(self.start)
        await self.client.sas_prompt(self.transaction)

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_human_has_affirmed(self) -> None:
        """Given a real prompt; When the human affirms it; Then retirement cannot reset consent."""
        await self.start_candidate()
        await self.exchange_as_initiator(self.start)
        self.prompt = await self.client.sas_prompt(self.transaction)
        await self.confirm()

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_start_only_authorization_is_not_pristine(self) -> None:
        """Given Start-only state; When proof authorization exists; Then do not retire."""
        await self.start_candidate()
        for attribute, value in (
            ("prompt", SasPrompt(self.transaction, 1, self.expected_peer, ())),
            ("affirmative", True), ("consumed", True),
        ):
            with self.subTest(attribute=attribute), patch.object(self.proof, attribute, value):
                self.assert_retirement_rejected()

    async def test_rejects_retirement_when_native_start_metadata_is_not_pristine(self) -> None:
        """Given created state; When role or negotiated evidence changes; Then preserve it."""
        await self.start_candidate()
        for attribute, value in (
            ("we_started_it", False), ("commitment", "commitment"),
            ("sas_accepted", True), ("verified_devices", [self.peer.id]),
            ("chosen_mac_method", "hkdf-hmac-sha256.v2"),
            ("chosen_key_agreement", "curve25519-hkdf-sha256"),
        ):
            with self.subTest(attribute=attribute), patch.object(self.sas, attribute, value):
                self.assert_retirement_rejected()

    async def test_rejects_retirement_when_native_candidate_is_canceled(self) -> None:
        """Given captured initiation; When it is canceled; Then preserve both entries."""
        await self.start_candidate()
        self.sas.cancel()

        self.assert_retirement_rejected()

    async def test_preserves_native_state_when_candidate_has_expired(self) -> None:
        """Given expired creation or idle age; When retiring; Then reject without cancel."""
        await self.start_candidate()
        for attribute in ("creation_time", "_last_event_time"):
            with self.subTest(attribute=attribute), patch.object(
                self.sas, attribute, self.sas.creation_time - timedelta(minutes=6),
            ):
                self.assert_retirement_rejected()
                self.assertFalse(self.sas.canceled)

    async def test_rejects_retirement_when_an_issuer_scope_is_active(self) -> None:
        """Given an active native scope; When retiring; Then preserve owner."""
        await self.start_candidate()

        with self.issuer.scope(self.transaction, (self.expected_peer,), operation="mac"):
            self.assert_retirement_rejected()
            self.assertTrue(self.issuer.active)

    async def test_rejects_retirement_when_client_confirmation_is_active(self) -> None:
        """Given active client confirmation; When retirement is tried; Then preserve owner."""
        await self.start_candidate()
        self.client._confirmation = (self.transaction, (self.expected_peer,))

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_another_live_same_peer_entry_exists(self) -> None:
        """Given a second live exact-peer SAS; When retirement is tried; Then leave both intact."""
        await self.start_candidate()
        other = Sas(self.connection.user_id, self.connection.device_id,
                    self.state.identity.ed25519, self.peer, "conflicting")
        self.client.key_verifications[other.transaction_id] = other

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_candidate_has_another_native_map_entry(self) -> None:
        """Given a native-map alias; When retiring; Then reject partial removal."""
        await self.start_candidate()
        self.client.key_verifications["alias"] = self.sas

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_candidate_is_not_the_captured_object(self) -> None:
        """Given a captured native; When an equal-ID candidate is passed; Then preserve owner."""
        await self.start_candidate()
        forged = Sas(self.connection.user_id, self.connection.device_id,
                     self.state.identity.ed25519, self.peer, self.transaction)

        self.assert_retirement_rejected(forged)

    async def test_rejects_retirement_when_native_map_owner_was_replaced(self) -> None:
        """Given retained proof; When native map owner changes; Then retirement cannot rebind."""
        await self.start_candidate()
        self.client.key_verifications[self.transaction] = Sas(
            self.connection.user_id, self.connection.device_id,
            self.state.identity.ed25519, self.peer, self.transaction,
        )

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_peer_cache_binding_changes(self) -> None:
        """Given captured peer keys; When an equal cache object replaces it; Then preserve proof."""
        await self.start_candidate()
        self.client.device_store[self.peer.user_id][self.peer.id] = OlmDevice(
            self.peer.user_id, self.peer.id, self.peer.keys.copy(),
        )

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_own_binding_changes(self) -> None:
        """Given captured own identity; When store binding changes; Then preserve proof."""
        await self.start_candidate()
        self.store.binding = replace(self.store.binding)

        self.assert_retirement_rejected()

    async def test_rejects_retirement_when_fresh_peer_evidence_does_not_match(self) -> None:
        """Given Start-only state; When fresh keys are absent or changed; Then preserve it."""
        await self.start_candidate()
        for fresh in ((), (replace(self.expected_peer, curve25519="changed-key"),)):
            with self.subTest(fresh=fresh), self.assertRaises(MatrixSessionError):
                self.issuer.retire_unconfirmed_initiator(self.sas, fresh)

            self.assertIs(self.client.key_verifications[self.transaction], self.sas)
            self.assertIs(self.issuer._transactions[self.transaction], self.proof)
            self.assertFalse(self.proof.consumed)
            self.assertFalse(self.sas.canceled)
            self.assertEqual(self.outgoing, [self.unrelated])

    async def test_rejects_retirement_when_native_initiator_was_never_captured(self) -> None:
        """Given bare SDK creation; When retiring; Then missing proof cannot authorize it."""
        start = self.client.create_key_verification(self.peer)
        transaction = start.content["transaction_id"]
        assert isinstance(transaction, str)
        native = self.client.key_verifications[transaction]

        with self.assertRaises(MatrixSessionError):
            self.client._issuer().retire_unconfirmed_initiator(native, (self.expected_peer,))

        self.assertIs(self.client.key_verifications[transaction], native)
        self.assertEqual(self.client._issuer()._transactions, {})
        self.assertFalse(native.canceled)
