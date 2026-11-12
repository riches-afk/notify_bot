import sqlite3
from contextlib import closing
from pathlib import Path

from relay_engine.infrastructure.matrix_api import Api
from relay_engine.infrastructure.matrix_store_api import OlmAccount
from tests.manual.matrix_state import MatrixIdentity
from tests.manual.matrix_wire import DeviceKeys, OneTimeKey


def changed_curve_keys(original: DeviceKeys, receiver_path: Path) -> DeviceKeys:
    with closing(sqlite3.connect(next(receiver_path.glob("*.db")))) as database:
        raw = database.execute("SELECT account FROM accounts").fetchone()[0]
    account = OlmAccount.from_pickle(raw, "DEFAULT_KEY")
    replacement = OlmAccount().identity_keys["curve25519"]
    changed = original.model_copy(update={"keys": original.keys | {
        f"curve25519:{original.device_id}": replacement,
    }})
    signed = changed.model_dump(exclude={"signatures"})
    signature = account.sign(Api.to_canonical_json(signed))
    return changed.model_copy(update={"signatures": {
        original.user_id: {f"ed25519:{original.device_id}": signature},
    }})


def malformed_one_time_key(identity: MatrixIdentity, receiver_path: Path) -> OneTimeKey:
    with closing(sqlite3.connect(next(receiver_path.glob("*.db")))) as database:
        raw = database.execute("SELECT account FROM accounts").fetchone()[0]
    account = OlmAccount.from_pickle(raw, "DEFAULT_KEY")
    signature = account.sign(Api.to_canonical_json({"key": "malformed"}))
    return OneTimeKey(key="malformed", signatures={identity.user_id: {
        f"ed25519:{identity.device_id}": signature,
    }})
