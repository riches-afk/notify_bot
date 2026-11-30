import asyncio
import os
from contextlib import ExitStack
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.sqlite_connection import SqliteSettings, _drain, _storage_errors
from relay_engine.infrastructure.sqlite_inbox import (
    _check_backup_destination,
    _now_ms,
    _SqliteInbox,
)
from relay_engine.infrastructure.sqlite_readonly import _open_existing_session


def _require_owned_file(path: Path, descriptor: int) -> None:
    current = os.stat(path, follow_symlinks=False)
    if not S_ISREG(current.st_mode) or not os.path.samestat(current, os.fstat(descriptor)):
        raise StorageError("io")


async def backup_database(settings: SqliteSettings, *, destination: Path) -> None:
    """Back up a supported existing database without initialization or runtime dependencies.

    The destination parent must already exist on a trusted local filesystem supporting
    hardlinks and SQLite WAL locks. Any existing destination entry is refused. Reserve
    a private 0600 file with O_CREAT|O_EXCL, then run the existing Online Backup engine
    through a hardlink inside an owned 0700 scratch directory, never through a replaced
    destination name. No live database file is copied.

    Only normal return confirms success. Failure or cancellation drains SQLite first,
    then truncates the reserved inode through its still-owned descriptor, without
    unlinking the destination or touching a replacement. The empty failed reservation
    remains for operator inspection/removal. If filesystem failure prevents invalidation,
    the safe StorageError still means the artifact must not be used as a valid backup.
    """
    primary: StorageError | ValueConstraintError | asyncio.CancelledError | None = None
    try:
        with _storage_errors(), ExitStack() as descriptors:
            descriptor: int | None = None
            completed = False
            try:
                with ExitStack() as scratch:
                    async with _open_existing_session(settings, readonly=True) as session:
                        if await _drain(asyncio.to_thread(destination.is_symlink)):
                            raise ValueConstraintError("backup destination must be new")
                        await _drain(asyncio.to_thread(
                            _check_backup_destination, settings.database, destination,
                        ))
                        try:
                            descriptor = os.open(
                                destination, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600,
                            )
                        except FileExistsError:
                            raise ValueConstraintError("backup destination must be new") from None
                        descriptors.callback(os.close, descriptor)
                        directory = scratch.enter_context(TemporaryDirectory(
                            prefix=".relay-backup-", dir=destination.parent,
                        ))
                        target = Path(directory) / "backup.db"
                        os.link(destination, target, follow_symlinks=False)
                        _require_owned_file(target, descriptor)
                        try:
                            await _SqliteInbox(session, settings, _now_ms).backup(target)
                        except (
                            StorageError, ValueConstraintError, asyncio.CancelledError,
                        ) as error:
                            primary = error
                            raise
                _require_owned_file(destination, descriptor)
                os.fsync(descriptor)
                completed = True
            finally:
                if descriptor is not None and not completed:
                    os.ftruncate(descriptor, 0)
                    os.fsync(descriptor)
    except (StorageError, ValueConstraintError, asyncio.CancelledError):
        if primary is not None:
            raise primary from None
        raise
