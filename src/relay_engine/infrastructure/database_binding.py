import os
from pathlib import Path

from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.database_binding import DatabaseBinding
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.runtime_files import database_at, file_identity, parent_directory


def inspect_database_binding(database: Path) -> DatabaseBinding:
    path = Path(os.path.abspath(database))
    try:
        with parent_directory(path) as parent:
            identity = file_identity(os.fstat(parent))
            try:
                existing = database_at(parent, path.name)
            except FileNotFoundError:
                existing = None
        return DatabaseBinding(path, identity, existing)
    except (OSError, RuntimeStateError, ValueError):
        raise CtrlError('binding') from None


def verify_database_binding(database: Path, expected: DatabaseBinding) -> None:
    if inspect_database_binding(database) != expected:
        raise CtrlError('binding')
