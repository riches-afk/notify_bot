import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final, NewType

from relay_engine.domain.errors import ValueConstraintError

MatrixClientId = NewType("MatrixClientId", str)
_CLIENT_ID: Final = re.compile(r"0|[1-9][0-9]{0,19}")
_UINT64_MAX: Final = (1 << 64) - 1


def parse_matrix_client_id(value: str) -> MatrixClientId:
    """Parse a canonical ASCII uint64 decimal string without normalizing it."""
    if _CLIENT_ID.fullmatch(value) is None or int(value) > _UINT64_MAX:
        raise ValueConstraintError("Matrix client id must be a canonical uint64 decimal string")
    return MatrixClientId(value)


def is_matrix_credential_name(client_id: MatrixClientId, name: str) -> bool:
    return (name in (f'{client_id}.json', f'.{client_id}.json.onboarding.lock')
            or re.fullmatch(rf'\.{client_id}\.json\.[0-9a-f]{{32}}\.tmp', name) is not None)


@dataclass(frozen=True, slots=True)
class MatrixStorageLayout:
    """Derive lexical paths; relative roots stay relative to the working directory."""

    base_path: Path

    def credential_path(self, client_id: MatrixClientId) -> Path:
        return self.base_path / "credential" / f"{client_id}.json"

    def crypto_store_path(self, client_id: MatrixClientId) -> Path:
        return self.base_path / "crypto" / client_id
