from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_sas_api import Sas
from tests.infrastructure.test_matrix_sas_initiator import SasInitiatorFixture


class SasFlowBindingTests(SasInitiatorFixture):
    async def test_persists_when_explicit_flow_completes_prompt_and_native_v2_mac(self) -> None:
        """Given a supplied flow ID; When affirmed native MACs finish; Then bound trust reopens."""
        flow = "approved-native-flow"

        start = await self.client.initiate_sas(self.expected_peer, transaction_id=flow)
        self.assertEqual(start.content["transaction_id"], flow)
        native = self.client.key_verifications[flow]
        self.assertEqual(native.transaction_id, flow)
        self.assertIs(native.other_olm_device, self.peer)
        await self.exchange_as_initiator(start)
        self.assertIs(self.sas, native)
        self.assertEqual(self.sas.chosen_mac_method, "hkdf-hmac-sha256.v2")
        self.assertEqual(self.remote.chosen_mac_method, "hkdf-hmac-sha256.v2")
        for message in (start, self.remote.accept_verification(),
                        self.sas.share_key(), self.remote.share_key()):
            self.assertEqual(message.content["transaction_id"], flow)
        self.prompt = await self.client.sas_prompt(flow)
        self.assertEqual(self.prompt.transaction_id, flow)
        self.assert_untrusted()
        local_mac = await self.confirm()
        self.assertEqual(local_mac.content["transaction_id"], flow)
        self.assert_untrusted()
        remote_mac = self.remote_mac()
        self.assertEqual(remote_mac.content["transaction_id"], flow)
        await self.receive(remote_mac)

        self.assertTrue(self.sas.verified)
        self.assertTrue(self.remote.verified)
        self.assert_reopened()

    async def test_requires_prompt_when_explicit_flow_receives_native_mac_first(self) -> None:
        """Given native keys; When peer MAC precedes any prompt; Then await affirmation."""
        start = await self.client.initiate_sas(self.expected_peer, transaction_id="mac-first-flow")
        await self.exchange_as_initiator(start)

        await self.receive(self.remote_mac())

        self.assertFalse(self.sas.verified)
        self.assert_untrusted()
        with self.assertRaises(MatrixSessionError):
            self.client.confirm_key_verification(self.transaction)
        self.prompt = await self.client.sas_prompt(self.transaction)
        self.assert_untrusted()
        await self.confirm()
        self.assertTrue(self.sas.verified)
        self.assert_reopened()

    async def test_preserves_native_and_proof_when_explicit_flow_collides(self) -> None:
        """Given captured initiation; When its ID is supplied again; Then neither owner changes."""
        start = await self.client.initiate_sas(self.expected_peer)
        flow = start.content["transaction_id"]
        assert isinstance(flow, str)
        native = self.client.key_verifications[flow]
        issuer = self.client._issuer()
        proof = issuer._transactions[flow]

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(self.expected_peer, transaction_id=flow)

        self.assertIs(self.client.key_verifications[flow], native)
        self.assertIs(issuer._transactions[flow], proof)
        self.assertFalse(proof.consumed)
        self.assertFalse(native.canceled)
        self.assert_untrusted()

    async def test_preserves_uncaptured_native_when_explicit_flow_collides(self) -> None:
        """Given bare SDK initiation; When its ID is supplied; Then do not replace or capture it."""
        start = self.client.create_key_verification(self.peer)
        flow = start.content["transaction_id"]
        assert isinstance(flow, str)
        native = self.client.key_verifications[flow]

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(self.expected_peer, transaction_id=flow)

        self.assertIs(self.client.key_verifications[flow], native)
        self.assertEqual(self.client._issuer()._transactions, {})
        self.assertFalse(native.canceled)
        self.assert_untrusted()

    async def test_preserves_proof_when_native_entry_is_missing_at_explicit_collision(self) -> None:
        """Given proof but no native entry; When reusing its ID; Then refuse reuse."""
        start = await self.client.initiate_sas(self.expected_peer)
        flow = start.content["transaction_id"]
        assert isinstance(flow, str)
        native = self.client.key_verifications.pop(flow)
        issuer = self.client._issuer()
        proof = issuer._transactions[flow]

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(self.expected_peer, transaction_id=flow)

        self.assertEqual(self.client.key_verifications, {})
        self.assertIs(issuer._transactions[flow], proof)
        self.assertIs(proof.sas, native)
        self.assertFalse(proof.consumed)

    async def test_preserves_native_when_collision_appears_during_fresh_query(self) -> None:
        """Given a free supplied ID; When HTTP adds a SAS; Then keep that native object."""
        flow = "query-collision"
        native = Sas(self.connection.user_id, self.connection.device_id,
                     self.state.identity.ed25519, self.peer, transaction_id=flow)
        self.query_hook = lambda: self.client.key_verifications.update({flow: native})

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(self.expected_peer, transaction_id=flow)

        self.assertIs(self.client.key_verifications[flow], native)
        self.assertEqual(self.client._issuer()._transactions, {})
        self.assertFalse(native.canceled)

    async def test_rejects_when_supplied_flow_id_is_empty(self) -> None:
        """Given an explicit empty ID; When initiating; Then do not substitute a random ID."""
        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(self.expected_peer, transaction_id="")

        self.assertEqual(self.client.key_verifications, {})
        self.assertEqual(self.client._issuer()._transactions, {})
