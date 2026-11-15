import hashlib
import json
import sqlite3
from typing import Final, Literal

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_store import (
    ADAPTER_SCHEMA,
    SDK_SCHEMA_DIGEST,
    GuardedMatrixStore,
)

ROOM_TOFU_SCHEMA: Final = (
    "CREATE TABLE relay_matrix_room_tofu (room_id TEXT PRIMARY KEY NOT NULL, "
    "version INTEGER NOT NULL CHECK(version=1), joined_users_json TEXT NOT NULL, "
    "devices_json TEXT NOT NULL)",
    "CREATE TRIGGER relay_matrix_room_tofu_update BEFORE UPDATE ON relay_matrix_room_tofu "
    "BEGIN SELECT RAISE(ABORT, 'immutable room tofu'); END",
    "CREATE TRIGGER relay_matrix_room_tofu_delete BEFORE DELETE ON relay_matrix_room_tofu "
    "BEGIN SELECT RAISE(ABORT, 'immutable room tofu'); END",
    "CREATE TRIGGER relay_matrix_room_tofu_insert BEFORE INSERT ON relay_matrix_room_tofu "
    "WHEN EXISTS(SELECT 1 FROM relay_matrix_room_tofu WHERE room_id=NEW.room_id) "
    "BEGIN SELECT RAISE(ABORT, 'immutable room tofu'); END",
)


def matrix_schema_version(database: sqlite3.Connection) -> Literal[1, 2]:
    rows = database.execute(
        "SELECT type,name,sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY type,name",
    ).fetchall()
    sdk_rows = [tuple(row) for row in rows if not row[1].startswith("relay_matrix_")]
    digest = hashlib.sha256(json.dumps(sdk_rows, separators=(",", ":")).encode()).hexdigest()
    adapter_sql = [row[2] for row in rows if row[1].startswith("relay_matrix_")]
    if digest != SDK_SCHEMA_DIGEST:
        raise MatrixSessionError("permanent")
    if len(adapter_sql) == len(ADAPTER_SCHEMA) and set(adapter_sql) == set(ADAPTER_SCHEMA):
        return 1
    schema_v2 = ADAPTER_SCHEMA + ROOM_TOFU_SCHEMA
    if len(adapter_sql) == len(schema_v2) and set(adapter_sql) == set(schema_v2):
        return 2
    raise MatrixSessionError("permanent")


@matrix_logging_scope()
def migrate_room_tofu(store: GuardedMatrixStore) -> None:
    database = store._connection()
    with store.database.atomic("IMMEDIATE"):
        if matrix_schema_version(database) == 1:
            for statement in ROOM_TOFU_SCHEMA:
                database.execute(statement)
