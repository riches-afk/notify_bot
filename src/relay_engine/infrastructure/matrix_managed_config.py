import os
from pathlib import Path
from stat import S_IMODE

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_storage import MatrixClientId, MatrixStorageLayout
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.runtime_files import database_at, parent_directory


def validate_matrix_root(base_path: Path) -> MatrixStorageLayout:
    """Inspect an existing private root without creating children or ownership locks."""
    layout = MatrixStorageLayout(Path(os.path.abspath(base_path)))
    try:
        _private_directory(layout.base_path)
    except (OSError, RuntimeStateError):
        raise ConfigurationError(
            "matrix.base_path", "existing private Matrix root is required",
        ) from None
    return layout


def _private_directory(path: Path) -> None:
    with parent_directory(path / ".metadata") as directory:
        if S_IMODE(os.fstat(directory).st_mode) != 0o700:
            raise RuntimeStateError("ownership")


def validate_matrix_storage(layout: MatrixStorageLayout, client_id: MatrixClientId) -> None:
    """Require registered crypto metadata; never open SQLite or create missing state."""
    store = layout.crypto_store_path(client_id)
    try:
        _private_directory(store.parent)
        _private_directory(store)
        with parent_directory(store / "crypto.db") as directory:
            _private_metadata(directory, "crypto.db")
            _private_metadata(directory, "owner.lock")
            for name in ("crypto.db-wal", "crypto.db-shm"):
                try:
                    _private_metadata(directory, name)
                except FileNotFoundError:
                    continue
    except (OSError, RuntimeStateError):
        raise ConfigurationError(
            "matrix_credentials", "registered crypto metadata is invalid",
        ) from None


def _private_metadata(directory: int, name: str) -> None:
    database_at(directory, name)
    if S_IMODE(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode) != 0o600:
        raise RuntimeStateError("ownership")
