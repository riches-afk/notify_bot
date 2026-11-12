import sqlite3
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from tests.infrastructure.matrix_fixture import MatrixFixture
from tests.infrastructure.matrix_sdk_fixture import AsyncClient, AsyncClientConfig


class MatrixStoreRetrustTests(MatrixFixture):
    def test_preserves_active_pin_when_either_fingerprint_changes(self) -> None:
        """Given active trust; When either key changes without revoke; Then keep keys and trust."""
        with create_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            store.pin_device(peer)
            original = store.read_pin(peer.user_id, peer.id)
            for field in ("ed25519", "curve25519"):
                replacement = self.peer()
                replacement.keys = peer.keys | {field: replacement.keys[field]}
                with self.subTest(field=field), self.assertRaises(MatrixSessionError):
                    store.pin_device(replacement)
                self.assertEqual(store.read_pin(peer.user_id, peer.id), original)
                self.assertFalse(replacement.verified)
                self.assertTrue(store.is_device_verified(peer))
                actual = dict(store.database.connection().execute("SELECT key_type,key FROM keys"))
                self.assertEqual(actual, peer.keys)

    def test_restores_new_sdk_keys_when_revoked_peer_is_explicitly_retrusted(self) -> None:
        """Given revoked real peer keys; When explicitly re-pinned; Then SDK restores new trust."""
        first, replacement = self.peer(), self.peer()
        with create_matrix_state(self.connection, self.path) as state:
            identity = state.identity
            store = state.attach_store()
            store.pin_device(first)
            store.revoke_pin(first)
        with open_matrix_state(self.connection, self.path) as state:
            state.attach_store().pin_device(replacement)
        with (
            patch("socket.socket", side_effect=AssertionError("network forbidden")),
            patch("socket.create_connection", side_effect=AssertionError("network forbidden")),
            matrix_logging_scope(),
            open_matrix_state(self.connection, self.path) as state,
        ):
            client = AsyncClient(
                self.connection.homeserver, user=self.connection.user_id,
                device_id=self.connection.device_id, store_path=str(self.path),
                config=AsyncClientConfig(
                    store=state.store_factory, store_name="crypto.db",
                    pickle_key=self.connection.pickle_key, encryption_enabled=True,
                    store_sync_tokens=True,
                ),
            )
            client.restore_login(self.connection.user_id, self.connection.device_id,
                                 self.connection.access_token)
            assert client.olm is not None
            restored = client.olm.device_store[replacement.user_id][replacement.id]
            store = state.attach_store()
            pin = store.read_pin(replacement.user_id, replacement.id)
            assert pin is not None
            self.assertEqual(restored.keys, replacement.keys)
            self.assertTrue(restored.verified)
            self.assertTrue(store.is_device_verified(restored))
            self.assertFalse(store.is_device_verified(first))
            self.assertEqual((pin.ed25519, pin.curve25519),
                             (replacement.ed25519, replacement.curve25519))
            self.assertFalse(pin.revoked)
            self.assertEqual(state.identity, identity)
            self.assertIsNone(client.client_session)

    def test_rolls_back_sdk_keys_when_revoked_pin_rotation_fails(self) -> None:
        """Given revoked keys and an aborting update; When re-pinning; Then preserve old state."""
        with create_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            first, replacement = self.peer(), self.peer()
            store.pin_device(first)
            store.revoke_pin(first)
            original = store.read_pin(first.user_id, first.id)
            database = store.database.connection()
            database.execute(
                "CREATE TRIGGER reject_rotation BEFORE UPDATE ON relay_matrix_pins "
                "BEGIN SELECT RAISE(ABORT, 'test rotation fault'); END",
            )
            with self.assertRaises(sqlite3.IntegrityError):
                store.pin_device(replacement)
            self.assertEqual(store.read_pin(first.user_id, first.id), original)
            self.assertEqual(dict(database.execute("SELECT key_type,key FROM keys")), first.keys)
            self.assertEqual(database.execute(
                "SELECT state FROM devicetruststate",
            ).fetchone(), (0,))
            self.assertFalse(replacement.verified)
            self.assertFalse(store.is_device_verified(first))
            self.assertFalse(database.in_transaction)

    def test_reactivates_same_keys_when_revoked_peer_is_explicitly_retrusted(self) -> None:
        """Given revoked fingerprints; When re-pinning the same keys; Then reactivate trust."""
        with create_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            store.pin_device(peer)
            store.revoke_pin(peer)
            store.pin_device(peer)
            pin = store.read_pin(peer.user_id, peer.id)
            assert pin is not None
            self.assertFalse(pin.revoked)
            self.assertTrue(peer.verified)
            self.assertTrue(store.is_device_verified(peer))

    def test_rejects_sdk_verification_when_pin_remains_revoked(self) -> None:
        """Given a revoked pin; When SDK directly verifies old or new keys; Then reject both."""
        with create_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            store.pin_device(peer)
            store.revoke_pin(peer)
            for device in (peer, self.peer()):
                with self.subTest(keys=device is peer), self.assertRaises(MatrixSessionError):
                    store.verify_device(device)
                self.assertFalse(store.is_device_verified(device))

    def test_rejects_insert_bypass_when_pin_is_active_or_revoked(self) -> None:
        """Given durable pins; When INSERT/REPLACE/upsert collides; Then never change or revive."""
        with create_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer, replacement = self.peer(), self.peer()
            store.pin_device(peer)
            for revoked in (False, True):
                if revoked:
                    store.revoke_pin(peer)
                original = store.read_pin(peer.user_id, peer.id)
                for keys in (peer.keys, replacement.keys):
                    for suffix in ("", " ON CONFLICT(user_id,device_id) DO UPDATE SET revoked=0"):
                        for verb in ("INSERT", "INSERT OR REPLACE", "INSERT OR IGNORE"):
                            with (
                                self.subTest(revoked=revoked, verb=verb, suffix=suffix,
                                             changed=keys != peer.keys),
                                self.assertRaises(sqlite3.IntegrityError),
                            ):
                                store.database.connection().execute(
                                    f"{verb} INTO relay_matrix_pins VALUES(?,?,?,?,0){suffix}",
                                    (peer.user_id, peer.id, keys["ed25519"], keys["curve25519"]),
                                )
                            self.assertEqual(store.read_pin(peer.user_id, peer.id), original)

    def test_rejects_update_bypass_when_active_keys_or_peer_identity_change(self) -> None:
        """Given a pin; When SQL changes active keys or identity even revoked; Then reject it."""
        with create_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            store.pin_device(peer)
            for field in ("ed25519", "curve25519"):
                with self.subTest(field=field), self.assertRaises(sqlite3.IntegrityError):
                    store.database.connection().execute(
                        f"UPDATE relay_matrix_pins SET {field}='changed',revoked=1",
                    )
            store.revoke_pin(peer)
            for field in ("user_id", "device_id"):
                with self.subTest(field=field), self.assertRaises(sqlite3.IntegrityError):
                    store.database.connection().execute(
                        f"UPDATE relay_matrix_pins SET {field}='changed'",
                    )
