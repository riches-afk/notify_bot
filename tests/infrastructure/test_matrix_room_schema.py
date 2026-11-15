import sqlite3
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_room_schema import (
    ROOM_TOFU_SCHEMA,
    migrate_room_tofu,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store import ADAPTER_SCHEMA
from tests.infrastructure.matrix_fixture import MatrixFixture


class MatrixRoomSchemaTests(MatrixFixture):
    def test_keeps_legacy_schema_when_state_is_created_and_opened(self) -> None:
        """Given manual state; When opened read-only; Then no TOFU schema is created."""
        self.provision()
        before = self.database.read_bytes()
        with open_matrix_state(self.connection, self.path):
            pass
        self.assertEqual(self.database.read_bytes(), before)
        with open_matrix_state(self.connection, self.path) as state:
            rows = state.attach_store().database.connection().execute(
                "SELECT sql FROM sqlite_schema WHERE name LIKE 'relay_matrix_%'",
            ).fetchall()
            self.assertEqual({row[0] for row in rows}, set(ADAPTER_SCHEMA))

    def test_preserves_identity_account_and_pins_when_explicitly_migrated(self) -> None:
        """Given v1 with old trust; When migrated; Then only additive empty schema changes."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            identity = state.identity
            store = state.attach_store()
            peer = self.peer()
            store.pin_device(peer)
            database = store.database.connection()
            tables = ("accounts", "relay_matrix_identity", "relay_matrix_pins",
                      "devicekeys", "keys", "devicetruststate", "storeversion")
            before = [database.execute(f"SELECT * FROM {table}").fetchall() for table in tables]
            migrate_room_tofu(store)
            after = [database.execute(f"SELECT * FROM {table}").fetchall() for table in tables]
            self.assertEqual(after, before)
            self.assertEqual(database.execute(
                "SELECT * FROM relay_matrix_room_tofu",
            ).fetchall(), [])
        before_bytes = self.database.read_bytes()
        with open_matrix_state(self.connection, self.path) as state:
            self.assertEqual(state.identity, identity)
        self.assertEqual(self.database.read_bytes(), before_bytes)
        with open_matrix_state(self.connection, self.path) as state:
            self.assertTrue(state.attach_store().is_device_verified(peer))

    def test_writes_nothing_when_exact_v2_is_migrated_again(self) -> None:
        """Given complete v2; When migration repeats; Then no DDL or data writes occur."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            migrate_room_tofu(store)
            statements: list[str] = []
            store.database.connection().set_trace_callback(statements.append)
            migrate_room_tofu(store)
            self.assertFalse(any(sql.startswith(("CREATE", "INSERT", "UPDATE", "DELETE"))
                                 for sql in statements))

    def test_rolls_back_all_ddl_when_migration_is_interrupted(self) -> None:
        """Given v1; When a later DDL statement fails; Then no partial v2 remains."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            with (
                patch("relay_engine.infrastructure.matrix_room_schema.ROOM_TOFU_SCHEMA",
                      ROOM_TOFU_SCHEMA + ("INVALID DDL",)),
                self.assertRaises(sqlite3.OperationalError),
            ):
                migrate_room_tofu(store)
            rows = store.database.connection().execute(
                "SELECT sql FROM sqlite_schema WHERE name LIKE 'relay_matrix_%'",
            ).fetchall()
            self.assertEqual({row[0] for row in rows}, set(ADAPTER_SCHEMA))
        with open_matrix_state(self.connection, self.path):
            pass

    def test_refuses_without_repair_when_schema_is_partial_or_unknown(self) -> None:
        """Given an incomplete or foreign manifest; When migrating; Then refuse unchanged."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            database = store.database.connection()
            for statement in (ROOM_TOFU_SCHEMA[0], "CREATE TABLE unexpected(value TEXT)"):
                with self.subTest(statement=statement), store.database.atomic("IMMEDIATE"):
                    database.execute(statement)
                    before = database.execute("SELECT * FROM sqlite_schema").fetchall()
                    with self.assertRaises(MatrixSessionError) as raised:
                        migrate_room_tofu(store)
                    self.assertEqual(raised.exception.category, "permanent")
                    self.assertEqual(database.execute("SELECT * FROM sqlite_schema").fetchall(),
                                     before)
                    database.execute("DROP TABLE " + (
                        "relay_matrix_room_tofu" if statement == ROOM_TOFU_SCHEMA[0]
                        else "unexpected"
                    ))

    def test_refuses_read_only_when_v2_manifest_is_incomplete(self) -> None:
        """Given partial v2 on disk; When opening; Then fail without completing migration."""
        self.provision()
        self.sql(ROOM_TOFU_SCHEMA[0])
        before = self.database.read_bytes()
        with self.assertRaises(MatrixSessionError):
            open_matrix_state(self.connection, self.path)
        self.assertEqual(self.database.read_bytes(), before)
