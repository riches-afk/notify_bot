import sqlite3
from contextlib import ExitStack
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import TYPE_CHECKING, Final

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_state_files import MatrixStateFiles
from relay_engine.infrastructure.matrix_store_api import (
    OlmAccount,
    OlmDevice,
    SqliteDatabase,
    SqliteStore,
)

if TYPE_CHECKING:
    from relay_engine.infrastructure.matrix_sas_proof import SasProofIssuer

SDK_VERSION: Final = "0.26.0"
SDK_SCHEMA_DIGEST: Final = "f098003018ce426cb54bdab5f9d1781c66069f0e8c8adb775f2a8fdbd05cadf1"
ADAPTER_SCHEMA: Final = (
    "CREATE TABLE relay_matrix_identity (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
    "version INTEGER NOT NULL CHECK(version=1), account_id INTEGER NOT NULL UNIQUE "
    "REFERENCES accounts(id), homeserver TEXT NOT NULL, user_id TEXT NOT NULL, "
    "device_id TEXT NOT NULL, ed25519 TEXT NOT NULL, curve25519 TEXT NOT NULL)",
    "CREATE TABLE relay_matrix_pins (user_id TEXT NOT NULL, device_id TEXT NOT NULL, "
    "ed25519 TEXT NOT NULL, curve25519 TEXT NOT NULL, revoked INTEGER NOT NULL "
    "CHECK(revoked IN (0,1)), PRIMARY KEY(user_id,device_id))",
    "CREATE TRIGGER relay_matrix_identity_update BEFORE UPDATE ON relay_matrix_identity "
    "BEGIN SELECT RAISE(ABORT, 'immutable identity'); END",
    "CREATE TRIGGER relay_matrix_identity_delete BEFORE DELETE ON relay_matrix_identity "
    "BEGIN SELECT RAISE(ABORT, 'immutable identity'); END",
    "CREATE TRIGGER relay_matrix_pins_update BEFORE UPDATE OF user_id,device_id,ed25519,"
    "curve25519 ON relay_matrix_pins WHEN OLD.user_id IS NOT NEW.user_id "
    "OR OLD.device_id IS NOT NEW.device_id OR (OLD.revoked=0 AND "
    "(OLD.ed25519 IS NOT NEW.ed25519 OR OLD.curve25519 IS NOT NEW.curve25519)) "
    "BEGIN SELECT RAISE(ABORT, 'immutable pin'); END",
    "CREATE TRIGGER relay_matrix_pins_delete BEFORE DELETE ON relay_matrix_pins "
    "BEGIN SELECT RAISE(ABORT, 'immutable pin'); END",
    "CREATE TRIGGER relay_matrix_identity_insert BEFORE INSERT ON relay_matrix_identity "
    "WHEN EXISTS(SELECT 1 FROM relay_matrix_identity) "
    "BEGIN SELECT RAISE(ABORT, 'immutable identity'); END",
    "CREATE TRIGGER relay_matrix_pins_insert BEFORE INSERT ON relay_matrix_pins "
    "WHEN EXISTS(SELECT 1 FROM relay_matrix_pins WHERE user_id=NEW.user_id "
    "AND device_id=NEW.device_id) "
    "BEGIN SELECT RAISE(ABORT, 'immutable pin'); END",
)


@dataclass(frozen=True, slots=True, repr=False)
class LocalIdentity:
    homeserver: str
    user_id: str
    device_id: str
    ed25519: str
    curve25519: str


@dataclass(frozen=True, slots=True, repr=False)
class DevicePin:
    user_id: str
    device_id: str
    ed25519: str
    curve25519: str
    revoked: bool


@dataclass(frozen=True, slots=True)
class StoreBinding:
    connection: MatrixConnection = field(repr=False)
    files: MatrixStateFiles = field(repr=False)
    identity: LocalIdentity = field(repr=False)


class GuardedMatrixStore(SqliteStore):
    """nio 0.26.0 hook; only MatrixState constructs this store under its live lock."""

    @matrix_logging_scope()
    def __init__(self, binding: StoreBinding, *, initialize: bool = False) -> None:
        if version("matrix-nio") != SDK_VERSION:
            raise MatrixSessionError("permanent")
        binding.files.check()
        self.binding = binding
        self._sas_issuer: SasProofIssuer | None = None
        self._initialize = initialize
        connection = binding.connection
        super().__init__(connection.user_id, connection.device_id,
                         str(binding.files.directory), connection.pickle_key, "crypto.db")

    def __repr__(self) -> str:
        return "GuardedMatrixStore()"

    def _create_database(self) -> SqliteDatabase:
        self.binding.files.check()
        database = SqliteDatabase(
            f"{self.binding.files.database.as_uri()}?mode=rw", uri=True, timeout=5.0,
            autoconnect=False, thread_safe=False,
            pragmas={"journal_mode": "wal", "synchronous": 2, "foreign_keys": 1,
                     "busy_timeout": 5000, "secure_delete": 1},
        )
        self._creation_cleanup.callback(database.close)
        return database

    def __post_init__(self) -> None:
        with ExitStack() as cleanup:
            self._creation_cleanup = cleanup
            if self._initialize:
                super().__post_init__()
            else:
                self.database_path = str(self.binding.files.database)
                self.database = self._create_database()
                self.database.connect()
            cleanup.pop_all()

    @matrix_logging_scope()
    def load_account(self) -> OlmAccount:
        account = super().load_account()
        if account is None or (
            account.identity_keys["ed25519"], account.identity_keys["curve25519"],
        ) != (self.binding.identity.ed25519, self.binding.identity.curve25519):
            raise MatrixSessionError("permanent")
        return account

    @matrix_logging_scope()
    def save_account(self, account: OlmAccount) -> None:
        if (account.identity_keys["ed25519"], account.identity_keys["curve25519"]) != (
            self.binding.identity.ed25519, self.binding.identity.curve25519,
        ):
            raise MatrixSessionError("permanent")
        super().save_account(account)

    def read_pin(self, user_id: str, device_id: str) -> DevicePin | None:
        row = self._connection().execute(
            "SELECT ed25519,curve25519,revoked FROM relay_matrix_pins "
            "WHERE user_id=? AND device_id=?", (user_id, device_id),
        ).fetchone()
        if row is None:
            return None
        return DevicePin(user_id, device_id, row[0], row[1], bool(row[2]))

    def _connection(self) -> sqlite3.Connection:
        self.binding.files.check()
        if self.database.is_closed():
            raise MatrixSessionError("permanent")
        return self.database.connection()

    @matrix_logging_scope()
    def save_device_keys(self, device_keys: dict[str, dict[str, OlmDevice]]) -> None:
        for devices in device_keys.values():
            for device in devices.values():
                pin = self.read_pin(device.user_id, device.id)
                if pin is not None and (pin.ed25519, pin.curve25519) != (
                    device.ed25519, device.curve25519,
                ):
                    raise MatrixSessionError("permanent")
        super().save_device_keys(device_keys)

    @matrix_logging_scope()
    def is_device_verified(self, device: OlmDevice) -> bool:
        pin = self.read_pin(device.user_id, device.id)
        return (
            pin is not None and not pin.revoked
            and (pin.ed25519, pin.curve25519) == (device.ed25519, device.curve25519)
            and super().is_device_verified(device)
        )

    @matrix_logging_scope()
    def verify_device(self, device: OlmDevice) -> bool:
        if self._sas_issuer is not None and self._sas_issuer.active:
            self._sas_issuer.consume(self, device)
            return self._persist_pin(device)
        pin = self.read_pin(device.user_id, device.id)
        if pin is None or pin.revoked or (pin.ed25519, pin.curve25519) != (
            device.ed25519, device.curve25519,
        ):
            raise MatrixSessionError("permanent")
        return super().verify_device(device)

    @matrix_logging_scope()
    def pin_device(self, device: OlmDevice) -> None:
        """Pin caller-authenticated signed keys after fresh manual comparison of both fingerprints.

        Only explicit revocation authorizes changed peer keys; SDK key-query saves cannot rotate
        pins. Persist SDK keys, the dual pin and verification together, or roll them all back.
        """
        self._persist_pin(device)

    def _persist_pin(self, device: OlmDevice) -> bool:
        if device.deleted or not device.ed25519 or not device.curve25519:
            raise MatrixSessionError("permanent")
        previous = device.trust_state
        committed = False
        try:
            with self.database.atomic("IMMEDIATE"):
                pin = self.read_pin(device.user_id, device.id)
                if pin is not None and not pin.revoked and (pin.ed25519, pin.curve25519) != (
                    device.ed25519, device.curve25519,
                ):
                    raise MatrixSessionError("permanent")
                super().save_device_keys({device.user_id: {device.id: device}})
                if pin is None:
                    self._connection().execute(
                        "INSERT INTO relay_matrix_pins VALUES(?,?,?,?,0)",
                        (device.user_id, device.id, device.ed25519, device.curve25519),
                    )
                else:
                    self._connection().execute(
                        "UPDATE relay_matrix_pins SET ed25519=?,curve25519=?,revoked=0 "
                        "WHERE user_id=? AND device_id=?",
                        (device.ed25519, device.curve25519, device.user_id, device.id),
                    )
                changed = super().verify_device(device)
            committed = True
            return changed
        finally:
            if not committed:
                device.trust_state = previous

    @matrix_logging_scope()
    def revoke_pin(self, device: OlmDevice) -> None:
        previous = device.trust_state
        committed = False
        try:
            with self.database.atomic("IMMEDIATE"):
                super().unverify_device(device)
                self._connection().execute(
                    "UPDATE relay_matrix_pins SET revoked=1 WHERE user_id=? AND device_id=?",
                    (device.user_id, device.id),
                )
            committed = True
        finally:
            if not committed:
                device.trust_state = previous

    @matrix_logging_scope()
    def close(self) -> None:
        self.database.close()
