import logging
import sqlite3
from pathlib import Path
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from relay_engine.infrastructure.matrix_store_api import SqliteDatabase
from tests.infrastructure.matrix_fixture import MatrixFixture
from tests.infrastructure.matrix_sdk_fixture import AsyncClient, AsyncClientConfig


class MatrixStoreLifecycleTests(MatrixFixture):
    def test_attaches_single_connection_when_normal_sdk_login_is_restored(self) -> None:
        """Given local creation; When normal nio restores login; Then reuse its owned store."""
        with create_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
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
            self.assertIs(client.store, store)
            self.assertIsNone(client.client_session)
            assert client.olm is not None
            self.assertEqual(client.olm.account.identity_keys, store.load_account().identity_keys)
        self.assertTrue(store.database.is_closed())

    def test_connects_once_with_pragmas_when_creating_before_first_sdk_write(self) -> None:
        """Given observed connections; When creating; Then configure the only one before DDL."""
        opened: list[sqlite3.Connection] = []
        settings: list[tuple[str, int, int, int]] = []

        class ObservedDatabase(SqliteDatabase):
            def _initialize_connection(self, connection: sqlite3.Connection) -> None:
                opened.append(connection)
                settings.append(tuple(connection.execute(f"PRAGMA {name}").fetchone()[0]
                                      for name in ("journal_mode", "synchronous", "foreign_keys",
                                                   "busy_timeout")))

        with (
            patch("relay_engine.infrastructure.matrix_store.SqliteDatabase", ObservedDatabase),
            create_matrix_state(self.connection, self.path),
        ):
            pass
        self.assertEqual(settings, [("wal", 2, 1, 5000)])
        self.assertEqual(len(opened), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            opened[0].execute("SELECT 1")

    def test_preserves_exclusion_when_physical_store_close_fails(self) -> None:
        """Given failed SQL close; When releasing the handle; Then keep lock until a real close."""
        self.provision()
        state = open_matrix_state(self.connection, self.path)
        self.addCleanup(state.close)
        store = state.attach_store()
        with patch.object(store.database, "close", side_effect=sqlite3.OperationalError("fault")):
            with self.assertRaises(sqlite3.OperationalError):
                state.close()
            with self.assertRaises(MatrixSessionError):
                open_matrix_state(self.connection, self.path)
        state.close()
        with open_matrix_state(self.connection, self.path):
            pass

    def test_restores_logger_filters_when_resources_close(self) -> None:
        """Given DEBUG SQL logging; When using stores; Then prevent SQL parameter disclosure."""
        logger = logging.getLogger("peewee")
        original = tuple(logger.filters)
        with self.assertLogs(level="DEBUG") as records:
            with create_matrix_state(self.connection, self.path) as state:
                store = state.attach_store()
                store.save_account(store.load_account())
                logging.getLogger("matrix.test").debug("application-marker")
            logger.debug("outside-marker")
        self.assertEqual(tuple(logger.filters), original)
        self.assertEqual(len(records.output), 2)
        self.assertIn("outside-marker", records.output[1])

    def test_propagates_when_readonly_storage_has_unexpected_io_failure(self) -> None:
        """Given an unexpected disk error; When validating; Then do not call it a Matrix failure."""
        self.provision()
        error = sqlite3.OperationalError("synthetic disk failure")
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR
        with (
            patch("relay_engine.infrastructure.matrix_state.sqlite3.connect", side_effect=error),
            self.assertRaises(sqlite3.OperationalError) as raised,
        ):
            open_matrix_state(self.connection, self.path)
        self.assertIs(raised.exception, error)

    def test_creates_private_files_when_local_creation_completes(self) -> None:
        """Given explicit creation; When inspecting; Then DB, lock and WAL sidecars are private."""
        with create_matrix_state(self.connection, self.path):
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o700)
            self.assertTrue((self.path / "crypto.db-wal").exists())
            for path in self.path.iterdir():
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_rejects_when_factory_arguments_differ_from_validated_binding(self) -> None:
        """Given a validated owner; When SDK arguments differ; Then reject before SDK writes."""
        self.provision()
        with (
            open_matrix_state(self.connection, self.path) as state,
            self.assertRaises(MatrixSessionError),
        ):
            state.store_factory(self.connection.user_id, self.connection.device_id,
                                str(Path("wrong")), self.connection.pickle_key, "crypto.db")
