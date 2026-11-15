from dataclasses import replace

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_store_api import OlmAccount, OlmDevice
from tests.infrastructure.matrix_device_fixture import SignedDevice
from tests.infrastructure.test_matrix_sas_initiator import SasInitiatorFixture


class SasInitiatorBindingTests(SasInitiatorFixture):
    async def test_rejects_when_expected_peer_differs_from_fresh_signed_keys(self) -> None:
        """Given signed peer keys; When either expected fingerprint differs; Then create no SAS."""
        expected = self.expected_peer
        for peer in (replace(expected, ed25519="stale-ed25519"),
                     replace(expected, curve25519="stale-curve25519")):
            with self.subTest(peer=peer):
                with self.assertRaises(MatrixSessionError):
                    await self.client.initiate_sas(peer)

                self.assertEqual(self.client.key_verifications, {})
                self.assert_untrusted()

    async def test_rejects_when_expected_device_is_absent_from_fresh_signed_keys(self) -> None:
        """Given expected keys; When query returns another device only; Then create no SAS."""
        expected = self.expected_peer
        self.signed = SignedDevice(self.peer.user_id, "OTHER")

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(expected)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_expected_user_differs_from_fresh_signed_keys(self) -> None:
        """Given signed keys for one user; When another user is expected; Then create no SAS."""
        expected = replace(self.expected_peer, user_id="@other:fixture.invalid")

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(expected)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_native_cached_device_is_absent(self) -> None:
        """Given fresh signed keys but no native device; When initiating; Then create no SAS."""
        expected = self.expected_peer
        del self.client.device_store[self.peer.user_id][self.peer.id]

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(expected)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_native_cached_device_is_deleted(self) -> None:
        """Given matching signed keys but deleted native device; When initiating; Then refuse it."""
        expected = self.expected_peer
        self.peer.deleted = True

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(expected)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_native_cached_keys_differ_from_expected_peer(self) -> None:
        """Given matching fresh keys; When either native cached key differs; Then create no SAS."""
        expected = self.expected_peer
        for key in ("ed25519", "curve25519"):
            with self.subTest(key=key):
                original = self.peer.keys[key]
                self.peer.keys[key] = "different-native-key"

                with self.assertRaises(MatrixSessionError):
                    await self.client.initiate_sas(expected)

                self.assertEqual(self.client.key_verifications, {})
                self.assert_untrusted()
                self.peer.keys[key] = original

    async def test_rejects_when_native_cached_identity_differs_from_expected_peer(self) -> None:
        """Given matching fresh keys; When native cached user/device differs; Then create no SAS."""
        expected = self.expected_peer
        for user, device in (
            (self.peer.user_id, "OTHER"), ("@other:fixture.invalid", self.peer.id),
        ):
            with self.subTest(user=user, device=device):
                self.client.device_store[self.peer.user_id][self.peer.id] = OlmDevice(
                    user, device, self.peer.keys.copy(),
                )

                with self.assertRaises(MatrixSessionError):
                    await self.client.initiate_sas(expected)

                self.assertEqual(self.client.key_verifications, {})
                self.assert_untrusted()

    async def test_rejects_when_signed_peer_rotates_during_query(self) -> None:
        """Given expected keys; When HTTP returns fresh replacement keys; Then refuse them."""
        expected = self.expected_peer

        def change() -> None:
            self.signed = SignedDevice(self.peer.user_id, self.peer.id)

        self.query_hook = change

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(expected)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_signed_peer_signature_is_invalid(self) -> None:
        """Given expected keys; When the TLS query signature is invalid; Then create no SAS."""
        self.signed.resign(SignedDevice().account)

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(self.expected_peer)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_native_device_is_replaced_during_query(self) -> None:
        """Given exact cached keys; When HTTP swaps an equal native object; Then create no SAS."""
        expected = self.expected_peer

        def change() -> None:
            self.client.device_store[self.peer.user_id][self.peer.id] = OlmDevice(
                self.peer.user_id, self.peer.id, self.peer.keys.copy(),
            )

        self.query_hook = change

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(expected)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_native_device_is_deleted_during_query(self) -> None:
        """Given a live native device; When HTTP marks it deleted; Then create no SAS."""
        expected = self.expected_peer
        self.query_hook = lambda: setattr(self.peer, "deleted", True)

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(expected)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_native_key_changes_during_query(self) -> None:
        """Given a live native device; When HTTP changes its curve key; Then create no SAS."""
        expected = self.expected_peer

        def change() -> None:
            self.peer.keys["curve25519"] = SignedDevice().account.curve25519_key.to_base64()

        self.query_hook = change

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(expected)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_local_account_changes_during_query(self) -> None:
        """Given the issuer's local identity; When HTTP replaces its native account; Then refuse."""
        olm = self.client.olm
        assert olm is not None
        self.query_hook = lambda: setattr(olm, "account", OlmAccount())

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(self.expected_peer)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_store_binding_is_replaced_during_query(self) -> None:
        """Given the issuer's store binding; When HTTP swaps an equal binding; Then refuse."""
        self.query_hook = lambda: setattr(self.store, "binding", replace(self.store.binding))

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(self.expected_peer)

        self.assertEqual(self.client.key_verifications, {})
        self.assert_untrusted()

    async def test_rejects_when_store_issuer_is_replaced_during_query(self) -> None:
        """Given an issuer; When HTTP detaches it from the store; Then return no Start."""
        self.query_hook = lambda: setattr(self.store, "_sas_issuer", None)

        with self.assertRaises(MatrixSessionError):
            await self.client.initiate_sas(self.expected_peer)

        self.assert_untrusted()
