import sqlite3
from contextlib import closing
from pathlib import Path

from relay_engine.domain.matrix_operations import MatrixIdentityReport, MatrixUntrustReport
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice


def inspect_matrix_identity(settings: MatrixOperatorSettings) -> MatrixIdentityReport:
    with matrix_logging_scope(), open_matrix_state(
        settings.connection, Path(settings.options.crypto_store_path),
    ) as state:
        identity = state.identity
        database_path = Path(settings.options.crypto_store_path).absolute() / "crypto.db"
        wal = Path(f"{database_path}-wal").exists()
        uri = f"{database_path.as_uri()}?mode=ro" + ("" if wal else "&immutable=1")
        with closing(sqlite3.connect(uri, uri=True)) as database:
            database.execute("PRAGMA query_only=ON")
            shared = database.execute("SELECT shared FROM accounts").fetchone()[0]
        return MatrixIdentityReport(
            identity.user_id, identity.device_id, identity.ed25519, identity.curve25519,
            "shared" if shared else "unshared",
        )


def untrust_matrix_device(
    settings: MatrixOperatorSettings, user_id: str, device_id: str,
) -> MatrixUntrustReport:
    with matrix_logging_scope(), open_matrix_state(
        settings.connection, Path(settings.options.crypto_store_path),
    ) as state:
        store = state.attach_store()
        device = store.load_device_keys()[user_id].get(device_id)
        pin = store.read_pin(user_id, device_id)
        if device is None and pin is not None:
            device = OlmDevice(user_id, device_id, {
                "ed25519": pin.ed25519, "curve25519": pin.curve25519,
            })
        if device is not None:
            store.revoke_pin(device)
        return MatrixUntrustReport(user_id, device_id)
