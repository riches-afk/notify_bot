import sqlite3
from contextlib import closing

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.infrastructure.matrix_fixture import MatrixFixture


class MatrixStoreTests(MatrixFixture):
    def test_preserves_identity_when_local_state_is_reopened(self) -> None:
        """Given an unshared local identity; When reopened; Then both keys remain stable."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            expected = state.identity
        with open_matrix_state(self.connection, self.path) as state:
            store = state.store_factory(
                self.connection.user_id, self.connection.device_id, str(self.path),
                self.connection.pickle_key, "crypto.db",
            )
            account = store.load_account()
            self.assertEqual(state.identity, expected)
            self.assertEqual(account.identity_keys["ed25519"], expected.ed25519)
            self.assertEqual(account.identity_keys["curve25519"], expected.curve25519)
            self.assertFalse(account.shared)

    def test_rejects_without_writes_when_identity_binding_mismatches(self) -> None:
        """Given bound state; When any configured identity/key differs; Then fail unchanged."""
        self.provision()
        before = self.database.read_bytes()
        for changes in (
            {"homeserver": "https://elsewhere.example.org"},
            {"user_id": "@other:example.org"}, {"device_id": "OTHER"},
            {"pickle_key": "wrong-private-key-" * 3},
        ):
            with self.subTest(field=tuple(changes)):
                with self.assertRaises(MatrixSessionError):
                    open_matrix_state(self.changed(**changes), self.path)
                self.assertEqual(self.database.read_bytes(), before)

    def test_rejects_without_writes_when_state_is_incomplete_or_unsupported(self) -> None:
        """Given invalid durable state; When runtime opens; Then never repair SDK schema."""
        self.provision()
        original = self.database.read_bytes()
        for sql in (
            "DELETE FROM accounts", "DROP TABLE relay_matrix_identity",
            "UPDATE storeversion SET version=99", "DROP TABLE keys",
            "ALTER TABLE accounts ADD COLUMN unexpected TEXT",
        ):
            with self.subTest(sql=sql):
                self.database.write_bytes(original)
                self.sql(sql)
                before = self.database.read_bytes()
                with self.assertRaises(MatrixSessionError):
                    open_matrix_state(self.connection, self.path)
                self.assertEqual(self.database.read_bytes(), before)

    def test_rejects_when_database_is_corrupt(self) -> None:
        """Given corrupt SQLite bytes; When opening; Then report only a safe permanent error."""
        self.provision()
        self.database.write_bytes(b"private-corrupt-material")
        with self.assertRaises(MatrixSessionError) as raised:
            open_matrix_state(self.connection, self.path)
        self.assertEqual(raised.exception.category, "permanent")
        self.assertNotIn("private-corrupt-material", str(raised.exception))

    def test_uses_durable_pragmas_when_store_connects(self) -> None:
        """Given a real SDK connection; When attached; Then all durability settings are active."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.store_factory(
                self.connection.user_id, self.connection.device_id, str(self.path),
                self.connection.pickle_key, "crypto.db",
            )
            connection = store.database.connection()
            actual = tuple(connection.execute(f"PRAGMA {name}").fetchone()[0] for name in (
                "journal_mode", "synchronous", "foreign_keys", "busy_timeout",
            ))
            self.assertEqual(actual, ("wal", 2, 1, 5000))

    def test_persists_pins_and_trust_when_state_reopens(self) -> None:
        """Given peer keys; When pinned and reopened; Then both fingerprints and trust persist."""
        self.provision()
        peer = self.peer()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            store.pin_device(peer)
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            pin = store.read_pin(peer.user_id, peer.id)
            assert pin is not None
            self.assertEqual((pin.ed25519, pin.curve25519), (peer.ed25519, peer.curve25519))
            self.assertFalse(pin.revoked)
            self.assertTrue(store.is_device_verified(peer))

    def test_refuses_key_replacement_when_revoked_pin_receives_background_keys(self) -> None:
        """Given a revoked pin; When SDK saves changed curve or signing keys; Then refuse them."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            store.pin_device(peer)
            store.revoke_pin(peer)
            self.assertFalse(store.is_device_verified(peer))
            for key in ("ed25519", "curve25519"):
                replacement = self.peer()
                original = peer.keys.copy()
                original[key] = replacement.keys[key]
                replacement.keys = original
                with self.assertRaises(MatrixSessionError):
                    store.save_device_keys({replacement.user_id: {replacement.id: replacement}})
            pin = store.read_pin(peer.user_id, peer.id)
            assert pin is not None
            self.assertTrue(pin.revoked)

    def test_rolls_back_sdk_trust_when_pin_write_fails(self) -> None:
        """Given an aborting pin trigger; When pinning; Then SDK keys/trust also roll back."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            connection = store.database.connection()
            connection.execute("CREATE TRIGGER reject_pin BEFORE INSERT ON relay_matrix_pins "
                               "BEGIN SELECT RAISE(ABORT, 'test fault'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                store.pin_device(peer)
            self.assertIsNone(store.read_pin(peer.user_id, peer.id))
            self.assertFalse(store.is_device_verified(peer))
            self.assertFalse(peer.verified)
            self.assertEqual(connection.execute("SELECT count(*) FROM devicekeys").fetchone(), (0,))

    def test_enforces_metadata_immutability_when_sql_update_is_attempted(self) -> None:
        """Given complete metadata; When mutated; Then SQLite refuses identity replacement."""
        self.provision()
        with (
            closing(sqlite3.connect(self.database)) as database,
            self.assertRaises(sqlite3.IntegrityError),
        ):
            database.execute("UPDATE relay_matrix_identity SET ed25519='replacement'")
