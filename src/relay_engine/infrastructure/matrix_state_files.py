import errno
import fcntl
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from stat import S_IMODE
from typing import Final

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.runtime_files import FILE_FLAGS, parent_directory, private_file

DATABASE_NAME: Final = "crypto.db"
LOCK_NAME: Final = "owner.lock"
_EXPECTED_ERRORS: Final = frozenset((
    errno.ENOENT, errno.EEXIST, errno.ENOTDIR, errno.ELOOP, errno.EACCES,
    errno.EPERM, errno.EAGAIN, errno.EISDIR, errno.EROFS,
))


@contextmanager
def filesystem_boundary(*, creating: bool = False) -> Iterator[None]:
    try:
        yield
    except RuntimeStateError:
        raise MatrixSessionError("permanent") from None
    except OSError as error:
        if creating or error.errno in _EXPECTED_ERRORS:
            raise MatrixSessionError("permanent") from None
        raise


class MatrixStateFiles:
    """Exclusive local ownership; no forks, live path swaps, or noncooperating writers."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory.absolute()
        self.database = self.directory / DATABASE_NAME
        self._stack = ExitStack()
        self._parent = -1
        self._lock = -1
        self._database = -1
        self.closed = True

    def acquire(self, *, create: bool = False) -> None:
        complete = False
        try:
            with filesystem_boundary(creating=create):
                self._parent = self._stack.enter_context(
                    parent_directory(self.database, create=create),
                )
                if S_IMODE(os.fstat(self._parent).st_mode) != 0o700:
                    raise MatrixSessionError("permanent")
                if create:
                    if os.listdir(self._parent):
                        raise MatrixSessionError("permanent")
                    descriptor = os.open(
                        LOCK_NAME, FILE_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                        0o600, dir_fd=self._parent,
                    )
                    os.close(descriptor)
                self._lock = self._stack.enter_context(private_file(self._parent, LOCK_NAME))
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if create:
                    descriptor = os.open(
                        DATABASE_NAME, FILE_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                        0o600, dir_fd=self._parent,
                    )
                    try:
                        os.fsync(descriptor)
                    finally:
                        os.close(descriptor)
                    os.fsync(self._parent)
                self._database = self._stack.enter_context(
                    private_file(self._parent, DATABASE_NAME),
                )
                self.closed = False
                self.check()
                complete = True
        finally:
            if not complete:
                self.close()

    def check(self) -> None:
        if self.closed:
            raise MatrixSessionError("permanent")
        with filesystem_boundary(), parent_directory(self.database) as parent:
            if not os.path.samestat(os.fstat(parent), os.fstat(self._parent)):
                raise MatrixSessionError("permanent")
            for name, expected in ((LOCK_NAME, self._lock), (DATABASE_NAME, self._database)):
                with private_file(parent, name) as descriptor:
                    if not os.path.samestat(os.fstat(descriptor), os.fstat(expected)):
                        raise MatrixSessionError("permanent")
            for name in os.listdir(parent):
                if name not in (LOCK_NAME, DATABASE_NAME, f"{DATABASE_NAME}-wal",
                                f"{DATABASE_NAME}-shm"):
                    raise MatrixSessionError("permanent")
                with private_file(parent, name):
                    continue

    def close(self) -> None:
        self._stack.close()
        self.closed = True
