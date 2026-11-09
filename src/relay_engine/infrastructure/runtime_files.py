import fcntl
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from stat import S_IMODE, S_ISDIR, S_ISREG, S_ISVTX
from typing import Final
from uuid import uuid4

from relay_engine.domain.runtime_status import FileIdentity, RuntimeStateError
from relay_engine.infrastructure.runtime_codec import MAX_SNAPSHOT_BYTES

DIRECTORY_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS: Final = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


def file_identity(info: os.stat_result) -> FileIdentity:
    return FileIdentity(info.st_dev, info.st_ino)


def _selected_parent(info: os.stat_result) -> None:
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise RuntimeStateError('ownership')


def _ancestor(info: os.stat_result) -> None:
    sticky_root = info.st_uid == 0 and bool(info.st_mode & S_ISVTX)
    if info.st_uid not in (0, os.geteuid()) or (info.st_mode & 0o022 and not sticky_root):
        raise RuntimeStateError('ownership')


def _mkdir(parent: int, name: str) -> None:
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
    except FileExistsError:
        return


@contextmanager
def parent_directory(database: Path, *, create: bool = False) -> Iterator[int]:
    """Walk every component without symlinks; create 0700 parents only under owned safe dirs.

    Root-owned sticky ancestors (such as /tmp) are traversable, never selected parents.
    Existing selected parents must be UID-owned and not group/world writable. No SQLite
    connection or database creation occurs here; live pathname swaps remain unsupported.
    """
    with ExitStack() as stack:
        descriptor = os.open('/', DIRECTORY_FLAGS)
        stack.callback(os.close, descriptor)
        _ancestor(os.fstat(descriptor))
        for name in database.absolute().parent.parts[1:]:
            try:
                child = os.open(name, DIRECTORY_FLAGS, dir_fd=descriptor)
            except FileNotFoundError:
                if not create:
                    raise
                _selected_parent(os.fstat(descriptor))
                _mkdir(descriptor, name)
                child = os.open(name, DIRECTORY_FLAGS, dir_fd=descriptor)
            stack.callback(os.close, child)
            descriptor = child
            _ancestor(os.fstat(descriptor))
        _selected_parent(os.fstat(descriptor))
        yield descriptor


def _private_directory(info: os.stat_result) -> None:
    if not S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or S_IMODE(info.st_mode) != 0o700:
        raise RuntimeStateError('ownership')


def _regular(info: os.stat_result, *, private: bool, retired: bool = False) -> None:
    links = (0, 1) if retired else (1,)
    if (not S_ISREG(info.st_mode) or info.st_nlink not in links or info.st_uid != os.geteuid()
            or info.st_mode & 0o022 or (private and S_IMODE(info.st_mode) != 0o600)):
        raise RuntimeStateError('ownership')


@contextmanager
def private_file(directory: int, name: str, *, create: bool = False) -> Iterator[int]:
    flags = FILE_FLAGS | (os.O_RDWR | os.O_CREAT if create else os.O_RDONLY)
    descriptor = os.open(name, flags, 0o600, dir_fd=directory)
    try:
        _regular(os.fstat(descriptor), private=True)
        current = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if not os.path.samestat(current, os.fstat(descriptor)):
            raise RuntimeStateError('ownership')
        yield descriptor
    finally:
        os.close(descriptor)


def database_at(parent: int, name: str) -> FileIdentity:
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    _regular(info, private=False)
    return file_identity(info)


@contextmanager
def sidecar_directory(parent: int, name: str) -> Iterator[int]:
    descriptor = os.open(f'.{name}.runtime', DIRECTORY_FLAGS, dir_fd=parent)
    try:
        _private_directory(os.fstat(descriptor))
        yield descriptor
    finally:
        os.close(descriptor)


def read_bytes(directory: int) -> bytes:
    """Read the opened version, including an inode retired by rename; reject multiple links."""
    with private_file(directory, 'owner.lock'):
        descriptor = os.open('snapshot.json', FILE_FLAGS | os.O_RDONLY, dir_fd=directory)
        try:
            info = os.fstat(descriptor)
            _regular(info, private=True, retired=True)
            length = info.st_size
            if length > MAX_SNAPSHOT_BYTES:
                raise RuntimeStateError('snapshot')
            raw = bytearray()
            while len(raw) < length:
                chunk = os.read(descriptor, length - len(raw))
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) != length or os.fstat(descriptor).st_size != length:
                raise RuntimeStateError('snapshot')
            return bytes(raw)
        finally:
            os.close(descriptor)


class OwnerFiles:
    """Own descriptors until physical close; cooperative flock assumes no fork or live swaps.

    CLOEXEC prevents exec inheritance, not fork inheritance. Only new cooperating runtime
    and administration compositions are excluded, never historical explicit openers.
    """

    def __init__(self, database: Path) -> None:
        self.database = database
        self.stack = ExitStack()
        self.lock_stack = ExitStack()
        self.parent = -1
        self.directory = -1
        self.lock = -1
        self.bound_database: FileIdentity | None = None

    def acquire(self) -> None:
        self.database = self.database.absolute()
        self.parent = self.stack.enter_context(parent_directory(self.database, create=True))
        try:
            self.bound_database = database_at(self.parent, self.database.name)
        except FileNotFoundError:
            self.bound_database = None
        _mkdir(self.parent, f'.{self.database.name}.runtime')
        self.directory = self.stack.enter_context(
            sidecar_directory(self.parent, self.database.name),
        )
        self.lock = self.lock_stack.enter_context(
            private_file(self.directory, 'owner.lock', create=True),
        )
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.check_paths()
        self.check_snapshot()

    def check_snapshot(self) -> None:
        try:
            with private_file(self.directory, 'snapshot.json'):
                return
        except FileNotFoundError:
            return

    def check_paths(self) -> None:
        with parent_directory(self.database) as current:
            if not os.path.samestat(os.fstat(current), os.fstat(self.parent)):
                raise RuntimeStateError('ownership')
            with sidecar_directory(current, self.database.name) as directory:
                if not os.path.samestat(os.fstat(directory), os.fstat(self.directory)):
                    raise RuntimeStateError('ownership')
        with private_file(self.directory, 'owner.lock') as lock:
            if not os.path.samestat(os.fstat(lock), os.fstat(self.lock)):
                raise RuntimeStateError('ownership')

    def write(self, raw: bytes, database: FileIdentity) -> None:
        if len(raw) > MAX_SNAPSHOT_BYTES:
            raise RuntimeStateError('publication')
        self.check_paths()
        current = database_at(self.parent, self.database.name)
        if (current != database
                or (self.bound_database is not None and current != self.bound_database)):
            raise RuntimeStateError('publication')
        self.bound_database = current
        self.check_snapshot()
        name = f'.snapshot-{uuid4().hex}'
        descriptor = os.open(name, FILE_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600, dir_fd=self.directory)
        pending = True
        try:
            _regular(os.fstat(descriptor), private=True)
            view = memoryview(raw)
            while view:
                written = os.write(descriptor, view)
                if written == 0:
                    raise RuntimeStateError('publication')
                view = view[written:]
            os.fsync(descriptor)
            self.check_paths()
            if database_at(self.parent, self.database.name) != current:
                raise RuntimeStateError('publication')
            self.check_snapshot()
            os.replace(name, 'snapshot.json', src_dir_fd=self.directory, dst_dir_fd=self.directory)
            pending = False
            os.fsync(self.directory)
        finally:
            os.close(descriptor)
            if pending:
                os.unlink(name, dir_fd=self.directory)

    def close(self) -> None:
        try:
            self.stack.close()
        finally:
            self.lock_stack.close()
