import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from stat import S_IMODE, S_ISDIR

from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.runtime_status import FileIdentity, RuntimeStateError
from relay_engine.infrastructure.runtime_files import (
    DIRECTORY_FLAGS,
    file_identity,
    parent_directory,
    private_file,
)


@contextmanager
def workspace_directory(path: Path) -> Iterator[int]:
    with ExitStack() as stack:
        try:
            descriptor = stack.enter_context(parent_directory(path / '.ctrl-anchor'))
        except (OSError, ValueError, RuntimeStateError):
            raise CtrlError('ownership') from None
        yield descriptor


def make_directory(parent: int, name: str) -> bool:
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
    except FileExistsError:
        return False
    os.fsync(parent)
    return True


@contextmanager
def private_directory(parent: int, name: str) -> Iterator[int]:
    descriptor = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
    try:
        info = os.fstat(descriptor)
        if (not S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or S_IMODE(info.st_mode) != 0o700
                or not os.path.samestat(info, os.stat(name, dir_fd=parent, follow_symlinks=False))):
            raise CtrlError('ownership')
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def private_descriptor(directory: int, name: str, *, create: bool = False) -> Iterator[int]:
    with ExitStack() as stack:
        try:
            descriptor = stack.enter_context(private_file(directory, name, create=create))
        except FileNotFoundError:
            raise
        except (OSError, RuntimeStateError):
            raise CtrlError('ownership') from None
        yield descriptor


def require_identity(descriptor: int, expected: FileIdentity) -> None:
    if file_identity(os.fstat(descriptor)) != expected:
        raise CtrlError('binding')
