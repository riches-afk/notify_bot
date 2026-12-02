from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from relay_engine.domain.matrix_storage import MatrixClientId, parse_matrix_client_id


@dataclass(frozen=True, slots=True)
class MatrixIdentityDeletion:
    config_path: Path = field(repr=False)
    client_id: MatrixClientId

    def __post_init__(self) -> None:
        parse_matrix_client_id(self.client_id)


@dataclass(frozen=True, slots=True)
class MatrixDeletionFile:
    relative_path: str
    is_directory: bool


@dataclass(frozen=True, slots=True)
class MatrixDeletionConfigChange:
    key: tuple[str, ...]
    old_values: tuple[str, ...]
    new_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MatrixDeletionPlan:
    client_id: MatrixClientId
    files: tuple[MatrixDeletionFile, ...]
    config_changes: tuple[MatrixDeletionConfigChange, ...]
    pending: bool
    config_path: Path = field(repr=False)
    root_path: Path = field(repr=False)


@dataclass(frozen=True, slots=True)
class MatrixDeletionResult:
    client_id: MatrixClientId
    status: Literal['deleted', 'cancelled', 'already_removed']


@dataclass(slots=True)
class MatrixDeletionError(Exception):
    client_id: MatrixClientId
    reason: Literal['unknown', 'binding', 'changed', 'retired', 'protected']

    def __str__(self) -> str:
        return f'Matrix identity {self.client_id!r} deletion failed ({self.reason})'
