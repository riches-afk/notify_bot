import hashlib
import json
import sqlite3
from contextlib import AbstractContextManager, closing
from pathlib import Path
from types import TracebackType

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_state_files import (
    DATABASE_NAME,
    MatrixStateFiles,
    filesystem_boundary,
)
from relay_engine.infrastructure.matrix_store import (
    ADAPTER_SCHEMA,
    SDK_SCHEMA_DIGEST,
    GuardedMatrixStore,
    LocalIdentity,
    StoreBinding,
)
from relay_engine.infrastructure.matrix_store_api import (
    LibolmPickleException,
    OlmAccount,
    PickleException,
)


def _identity(connection: MatrixConnection, account: OlmAccount) -> LocalIdentity:
    return LocalIdentity(connection.homeserver, connection.user_id, connection.device_id,
                         account.identity_keys["ed25519"], account.identity_keys["curve25519"])


def inspect_local_identity(connection: MatrixConnection, files: MatrixStateFiles) -> LocalIdentity:
    """Validate existing SQLite and native crypto before any SDK constructor or login restore."""
    files.check()
    wal = Path(f"{files.database}-wal").exists()
    if wal and not Path(f"{files.database}-shm").exists():
        raise MatrixSessionError("permanent")
    uri = f"{files.database.as_uri()}?mode=ro" + ("" if wal else "&immutable=1")
    try:
        with closing(sqlite3.connect(uri, uri=True)) as database:
            database.row_factory = sqlite3.Row
            database.execute("PRAGMA query_only=ON")
            database.execute("BEGIN")
            if tuple(database.execute("PRAGMA quick_check").fetchone()) != ("ok",):
                raise MatrixSessionError("permanent")
            if database.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise MatrixSessionError("permanent")
            rows = database.execute(
                "SELECT type,name,sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY type,name",
            ).fetchall()
            sdk_rows = [tuple(row) for row in rows if not row[1].startswith("relay_matrix_")]
            encoded = json.dumps(sdk_rows, separators=(",", ":")).encode()
            digest = hashlib.sha256(encoded).hexdigest()
            adapter_sql = {row[2] for row in rows if row[1].startswith("relay_matrix_")}
            if digest != SDK_SCHEMA_DIGEST or adapter_sql != set(ADAPTER_SCHEMA):
                raise MatrixSessionError("permanent")
            versions = [tuple(row) for row in database.execute(
                "SELECT id,version FROM storeversion",
            )]
            if versions != [(1, 2)]:
                raise MatrixSessionError("permanent")
            accounts = database.execute("SELECT * FROM accounts").fetchall()
            metadata = database.execute("SELECT * FROM relay_matrix_identity").fetchall()
            if len(accounts) != 1 or len(metadata) != 1:
                raise MatrixSessionError("permanent")
            account, stored = accounts[0], metadata[0]
            if (account["user_id"], account["device_id"], account["shared"]) not in (
                (connection.user_id, connection.device_id, 0),
                (connection.user_id, connection.device_id, 1),
            ) or (stored["singleton"], stored["version"], stored["account_id"]) != (
                1, 1, account["id"],
            ):
                raise MatrixSessionError("permanent")
            raw: bytes = account["account"]
            if not isinstance(raw, bytes):
                raise MatrixSessionError("permanent")
            decoded = OlmAccount.from_pickle(raw, connection.pickle_key, bool(account["shared"]))
            if decoded.upgrade_pickle:
                raise MatrixSessionError("permanent")
            identity = _identity(connection, decoded)
            if (stored["homeserver"], stored["user_id"], stored["device_id"],
                stored["ed25519"], stored["curve25519"]) != (
                identity.homeserver, identity.user_id, identity.device_id,
                identity.ed25519, identity.curve25519,
            ):
                raise MatrixSessionError("permanent")
            return identity
    except (PickleException, LibolmPickleException, UnicodeError):
        raise MatrixSessionError("permanent") from None
    except sqlite3.DatabaseError as error:
        if error.sqlite_errorcode & 0xff in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            raise MatrixSessionError("permanent") from None
        raise


class MatrixState(AbstractContextManager["MatrixState"]):
    """Own the lock until HTTP is physically drained and the single SDK connection closes.

    Pass store_factory explicitly to AsyncClientConfig(store=..., store_name=DATABASE_NAME,
    pickle_key=connection.pickle_key). SDK restore_login calls that factory synchronously.
    Close/drain HTTP first, then close this handle. No network work occurs in this module.
    State entry/cleanup and overridden store methods scope their own logs, not the handle's
    lifetime. Callers must wrap full SDK operations (including restore_login, inherited store
    methods and physical SDK cleanup) in matrix_logging_scope; this is not universal filtering.
    """

    def __init__(self, binding: StoreBinding) -> None:
        self._binding = binding
        self.identity = binding.identity
        self._store: GuardedMatrixStore | None = None
        self._sdk_attached = False

    def attach_store(self) -> GuardedMatrixStore:
        self._binding.files.check()
        if self._store is None:
            self._store = GuardedMatrixStore(self._binding)
        if self._store.database.is_closed():
            raise MatrixSessionError("permanent")
        return self._store

    def store_factory(
        self, user_id: str, device_id: str, store_path: str,
        pickle_key: str = "", database_name: str = "",
    ) -> GuardedMatrixStore:
        connection = self._binding.connection
        if self._sdk_attached:
            raise MatrixSessionError("permanent")
        if (user_id, device_id, Path(store_path).absolute(), pickle_key, database_name) != (
            connection.user_id, connection.device_id, self._binding.files.directory,
            connection.pickle_key, DATABASE_NAME,
        ):
            raise MatrixSessionError("permanent")
        store = self.attach_store()
        self._sdk_attached = True
        return store

    def close(self) -> None:
        if self._store is not None:
            self._store.close()
        self._binding.files.close()

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


@matrix_logging_scope()
def open_matrix_state(connection: MatrixConnection, directory: Path) -> MatrixState:
    files = MatrixStateFiles(directory)
    complete = False
    try:
        files.acquire()
        with filesystem_boundary():
            identity = inspect_local_identity(connection, files)
        state = MatrixState(StoreBinding(connection, files, identity))
        complete = True
        return state
    finally:
        if not complete:
            files.close()


@matrix_logging_scope()
def create_matrix_state(connection: MatrixConnection, directory: Path) -> MatrixState:
    """Explicit LOCAL creation only; remote absence authorization/key upload belong to caller.

    Never overwrite or resume partial creation. A complete unshared identity reopens normally
    after uncertain remote upload; callers must never create a replacement identity for it.
    """
    files = MatrixStateFiles(directory)
    store: GuardedMatrixStore | None = None
    complete = False
    try:
        files.acquire(create=True)
        account = OlmAccount()
        identity = _identity(connection, account)
        binding = StoreBinding(connection, files, identity)
        with filesystem_boundary(creating=True):
            store = GuardedMatrixStore(binding, initialize=True)
            with store.database.atomic("IMMEDIATE"):
                for statement in ADAPTER_SCHEMA:
                    store.database.connection().execute(statement)
                store.save_account(account)
                store.database.connection().execute(
                    "INSERT INTO relay_matrix_identity VALUES(1,1,1,?,?,?,?,?)",
                    (identity.homeserver, identity.user_id, identity.device_id,
                     identity.ed25519, identity.curve25519),
                )
        state = MatrixState(binding)
        state._store = store
        complete = True
        return state
    finally:
        if not complete:
            if store is not None:
                store.close()
            files.close()
