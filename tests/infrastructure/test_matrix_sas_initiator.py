from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationAccept,
    KeyVerificationKey,
    KeyVerificationStart,
    Sas,
    ToDeviceMessage,
)
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.infrastructure.matrix_sas_fixture import SasExchangeFixture


class SasInitiatorFixture(SasExchangeFixture):
    @property
    def expected_peer(self) -> VerifiedMatrixDevice:
        return VerifiedMatrixDevice(
            self.peer.user_id, self.peer.id, self.peer.ed25519, self.peer.curve25519,
        )

    async def exchange_as_initiator(self, start: ToDeviceMessage, *, emoji: bool = True) -> None:
        transaction = start.content["transaction_id"]
        assert isinstance(transaction, str)
        self.transaction = transaction
        self.sas = self.client.key_verifications[transaction]
        event = self.event(start)
        assert isinstance(event, KeyVerificationStart)
        event.sender = self.connection.user_id
        self.remote = Sas.from_key_verification_start(
            self.peer.user_id, self.peer.id, self.peer.ed25519,
            self.remote.other_olm_device, event,
        )
        if not emoji:
            self.remote.short_auth_string = ["decimal"]
        await self.receive(self.remote.accept_verification())
        key = self.event(self.sas.share_key())
        assert isinstance(key, KeyVerificationKey)
        key.sender = self.connection.user_id
        self.remote.receive_key_event(key)
        await self.receive(self.remote.share_key())
        self.assertFalse(self.sas.canceled)
        self.assertFalse(self.remote.canceled)
        self.assertEqual(self.sas.get_emoji(), self.remote.get_emoji())


class SasInitiatorTests(SasInitiatorFixture):
    async def test_persists_when_peer_mac_follows_local_confirmation(self) -> None:
        """Given captured native initiation; When local confirms first; Then dual trust reopens."""
        start = await self.client.initiate_sas(self.expected_peer)
        await self.exchange_as_initiator(start)
        self.prompt = await self.client.sas_prompt(self.transaction)
        self.assertEqual(self.prompt.peer, self.expected_peer)
        self.assertEqual(self.prompt.emoji, tuple(self.remote.get_emoji()))
        self.assert_untrusted()

        await self.confirm()
        self.assert_untrusted()
        await self.receive(self.remote_mac())

        self.assertTrue(self.sas.verified)
        self.assertTrue(self.remote.verified)
        self.assert_reopened()

    async def test_persists_when_local_confirmation_follows_peer_mac(self) -> None:
        """Given captured initiation; When peer MAC arrives first; Then dual trust reopens."""
        start = await self.client.initiate_sas(self.expected_peer)
        await self.exchange_as_initiator(start)
        self.prompt = await self.client.sas_prompt(self.transaction)
        await self.receive(self.remote_mac())
        self.assertFalse(self.sas.verified)
        self.assert_untrusted()

        await self.confirm()

        self.assertTrue(self.sas.verified)
        self.assertTrue(self.remote.verified)
        self.assert_reopened()

    async def test_returns_unsent_start_when_fresh_peer_matches_native_cache(self) -> None:
        """Given signed TLS keys and cache; When initiating; Then return Start without trust."""
        expected = self.expected_peer

        start = await self.client.initiate_sas(expected)

        self.assertEqual(start.type, "m.key.verification.start")
        self.assertEqual((start.recipient, start.recipient_device),
                         (expected.user_id, expected.device_id))
        transaction = start.content["transaction_id"]
        assert isinstance(transaction, str)
        sas = self.client.key_verifications[transaction]
        self.assertIsInstance(sas, Sas)
        self.assertIs(sas.other_olm_device, self.peer)
        self.assertIsNone(sas.established_sas)
        self.assertEqual(self.queries, 1)
        olm = self.client.olm
        assert olm is not None
        self.assertEqual(olm.outgoing_to_device_messages, [])
        self.assert_untrusted()

    async def test_rejects_prompt_when_native_creation_has_no_captured_proof(self) -> None:
        """Given bare SDK creation and shared keys; When requesting a prompt; Then refuse it."""
        await self.exchange_as_initiator(self.client.create_key_verification(self.peer))

        with self.assertRaises(MatrixSessionError):
            await self.client.sas_prompt(self.transaction)

        self.assert_untrusted()

    async def test_rejects_prompt_when_initiator_negotiates_decimal_only(self) -> None:
        """Given an actual decimal-only Accept; When requesting emoji; Then refuse without trust."""
        start = await self.client.initiate_sas(self.expected_peer)
        await self.exchange_as_initiator(start, emoji=False)
        self.assertEqual(self.sas.short_auth_string, ["decimal"])
        self.assertIsNotNone(self.sas.established_sas)

        with self.assertRaises(MatrixSessionError):
            await self.client.sas_prompt(self.transaction)

        self.assert_untrusted()

    async def test_rejects_prompt_when_responder_negotiates_decimal_only(self) -> None:
        """Given an actual decimal-only Start; When requesting emoji; Then refuse without trust."""
        start = self.remote.start_verification()
        start.content["short_authentication_string"] = ["decimal"]
        await self.receive(start)
        sas = self.client.key_verifications[self.transaction]
        accept = self.event(sas.accept_verification())
        assert isinstance(accept, KeyVerificationAccept)
        accept.sender = self.connection.user_id
        self.remote.receive_accept_event(accept)
        await self.receive(self.remote.share_key())
        self.assertEqual(sas.short_auth_string, ["decimal"])
        self.assertIsNotNone(sas.established_sas)

        with self.assertRaises(MatrixSessionError):
            await self.client.sas_prompt(self.transaction)

        self.assert_untrusted()

    async def test_rejects_when_transaction_is_replaced_during_confirmation_query(self) -> None:
        """Given a captured initiator prompt; When HTTP replaces its SAS object; Then refuse it."""
        start = await self.client.initiate_sas(self.expected_peer)
        await self.exchange_as_initiator(start)
        self.prompt = await self.client.sas_prompt(self.transaction)

        def change() -> None:
            self.client.key_verifications[self.transaction] = Sas(
                self.connection.user_id, self.connection.device_id,
                self.state.identity.ed25519, self.peer, self.transaction,
            )

        self.query_hook = change

        with self.assertRaises(MatrixSessionError):
            await self.confirm()

        self.assert_untrusted()

    async def test_rejects_when_native_cache_is_replaced_during_prompt_query(self) -> None:
        """Given shared keys; When HTTP replaces the cached device; Then refuse the prompt."""
        start = await self.client.initiate_sas(self.expected_peer)
        await self.exchange_as_initiator(start)

        def change() -> None:
            self.client.device_store[self.peer.user_id][self.peer.id] = OlmDevice(
                self.peer.user_id, self.peer.id, self.peer.keys.copy(),
            )

        self.query_hook = change

        with self.assertRaises(MatrixSessionError):
            await self.client.sas_prompt(self.transaction)

        self.assert_untrusted()
