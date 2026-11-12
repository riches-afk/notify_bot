import sqlite3
from contextlib import closing
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from relay_engine.infrastructure.matrix_store import ADAPTER_SCHEMA
from relay_engine.infrastructure.matrix_store_api import OlmAccount
from tests.infrastructure.matrix_fixture import MatrixFixture


class MatrixStoreValidationTests(MatrixFixture):
    def test_rejects_when_native_account_fingerprints_differ_from_metadata(self) -> None:
        """Given a different real encrypted account; When validating; Then reject both-key drift."""
        self.provision()
        replacement = OlmAccount().pickle(self.connection.pickle_key)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE accounts SET account=?", (replacement,))
        before = self.database.read_bytes()
        with self.assertRaises(MatrixSessionError):
            open_matrix_state(self.connection, self.path)
        self.assertEqual(self.database.read_bytes(), before)

    def test_rejects_when_each_metadata_fingerprint_is_inconsistent(self) -> None:
        """Given tampered metadata with original schema; When validating; Then compare both keys."""
        self.provision()
        original = self.database.read_bytes()
        for field in ("ed25519", "curve25519", "homeserver", "user_id", "device_id"):
            with self.subTest(field=field):
                self.database.write_bytes(original)
                with closing(sqlite3.connect(self.database)) as database, database:
                    database.execute("DROP TRIGGER relay_matrix_identity_update")
                    database.execute(f"UPDATE relay_matrix_identity SET {field}='changed'")
                    database.execute(ADAPTER_SCHEMA[2])
                with self.assertRaises(MatrixSessionError):
                    open_matrix_state(self.connection, self.path)

    def test_rejects_when_account_pickle_is_invalid_utf8_or_crypto(self) -> None:
        """Given corrupt account bytes; When validating; Then fail safely without replacing them."""
        self.provision()
        for raw in (b"\xff", b"not-a-crypto-pickle"):
            with closing(sqlite3.connect(self.database)) as database, database:
                database.execute("UPDATE accounts SET account=?", (raw,))
            with self.assertRaises(MatrixSessionError):
                open_matrix_state(self.connection, self.path)

    def test_rejects_when_metadata_row_or_account_row_is_missing(self) -> None:
        """Given schema but incomplete identity rows; When opening; Then refuse regeneration."""
        self.provision()
        original = self.database.read_bytes()
        for statements in (
            ("DELETE FROM accounts",),
            ("DROP TRIGGER relay_matrix_identity_delete", "DELETE FROM relay_matrix_identity",
             ADAPTER_SCHEMA[3]),
        ):
            self.database.write_bytes(original)
            with closing(sqlite3.connect(self.database)) as database, database:
                for statement in statements:
                    database.execute(statement)
            with self.assertRaises(MatrixSessionError):
                open_matrix_state(self.connection, self.path)

    def test_refuses_partial_creation_when_native_account_save_is_interrupted(self) -> None:
        """Given a real creation interrupted before commit; When retried; Then fail closed."""
        with (
            patch("relay_engine.infrastructure.matrix_store.GuardedMatrixStore.save_account",
                  side_effect=sqlite3.OperationalError("synthetic failure")),
            self.assertRaises(sqlite3.OperationalError),
        ):
            create_matrix_state(self.connection, self.path)
        for opener in (open_matrix_state, create_matrix_state):
            with self.assertRaises(MatrixSessionError):
                opener(self.connection, self.path)

    def test_unsets_sdk_trust_when_pin_is_revoked(self) -> None:
        """Given a durable verified pin; When revoked; Then persisted SDK trust is unset too."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            store.pin_device(peer)
            store.revoke_pin(peer)
            actual = store.database.connection().execute(
                "SELECT state FROM devicetruststate",
            ).fetchone()
            self.assertEqual(actual, (0,))
            self.assertFalse(peer.verified)

    def test_refuses_when_sdk_key_query_replaces_pinned_keys(self) -> None:
        """Given pinned keys; When SDK saves changed keys; Then retain original trust binding."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            store.pin_device(self.peer())
            replacement = self.peer()
            with self.assertRaises(MatrixSessionError):
                store.save_device_keys({replacement.user_id: {replacement.id: replacement}})

    def test_refuses_when_sdk_verifies_without_a_pin(self) -> None:
        """Given an unpinned peer; When SDK verifies directly; Then refuse bypassing pins."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            store.save_device_keys({peer.user_id: {peer.id: peer}})
            with self.assertRaises(MatrixSessionError):
                store.verify_device(peer)

    def test_rejects_when_replace_statement_changes_an_immutable_pin(self) -> None:
        """Given a durable pin; When SQLite REPLACE changes keys; Then reject replacement too."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            peer = self.peer()
            store.pin_device(peer)
            with self.assertRaises(sqlite3.IntegrityError):
                store.database.connection().execute(
                    "INSERT OR REPLACE INTO relay_matrix_pins VALUES(?,?,?,?,0)",
                    (peer.user_id, peer.id, self.peer().ed25519, peer.curve25519),
                )

    def test_rejects_when_replace_statement_changes_local_identity(self) -> None:
        """Given immutable identity; When SQLite REPLACE changes it; Then preserve original keys."""
        self.provision()
        with (
            closing(sqlite3.connect(self.database)) as database,
            self.assertRaises(sqlite3.IntegrityError),
        ):
            database.execute(
                "INSERT OR REPLACE INTO relay_matrix_identity "
                "SELECT singleton,version,account_id,homeserver,user_id,device_id,"
                "'replacement',curve25519 FROM relay_matrix_identity",
            )
