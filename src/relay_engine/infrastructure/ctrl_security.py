import errno
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from stat import S_IMODE, S_ISDIR, S_ISLNK, S_ISREG, S_ISVTX

from relay_engine.domain.ctrl_diagnostics import DiagnosticResource, FileKind, FilesystemDetail
from relay_engine.domain.ctrl_diagnostics_codes import FilesystemCode
from relay_engine.domain.runtime_status import FileIdentity
from relay_engine.infrastructure.ctrl_fs_diagnostics import (
    closing_descriptor,
    ctrl_resource,
    display_resource,
    filesystem_error,
    parent_resource,
)
from relay_engine.infrastructure.runtime_files import DIRECTORY_FLAGS, FILE_FLAGS, file_identity


def _kind(info: os.stat_result) -> FileKind:
    if S_ISDIR(info.st_mode):
        return 'directory'
    if S_ISREG(info.st_mode):
        return 'regular'
    return 'symlink' if S_ISLNK(info.st_mode) else 'other'


def check_metadata(
    info: os.stat_result, resource: DiagnosticResource, *, directory: bool = False,
    private: bool = True, ancestor: bool = False,
) -> None:
    expected: FileKind = 'directory' if directory else 'regular'
    code: FilesystemCode | None = None
    if S_ISLNK(info.st_mode):
        code = 'path_symlink'
    elif _kind(info) != expected:
        code = 'path_type_mismatch'
    elif info.st_uid not in ((0, os.geteuid()) if ancestor else (os.geteuid(),)):
        code = 'path_owner_mismatch'
    elif not directory and info.st_nlink != 1:
        code = 'path_hardlinked'
    elif ((private and S_IMODE(info.st_mode) != (0o700 if directory else 0o600))
          or (not private and info.st_mode & 0o022 and not (
              ancestor and info.st_uid == 0 and info.st_mode & S_ISVTX))):
        code = 'path_mode_mismatch'
    if code is not None:
        raise filesystem_error(resource, 'validate', FilesystemDetail(
            code=code, expected_mode=(0o700 if directory else 0o600) if private else None,
            expected_kind=expected, actual_kind=_kind(info), expected_uid=os.geteuid(),
            actual_uid=info.st_uid, actual_mode=S_IMODE(info.st_mode), link_count=info.st_nlink,
        ))


@contextmanager
def workspace_directory(path: Path, resource: DiagnosticResource | None = None) -> Iterator[int]:
    resource = resource if resource is not None else display_resource('workspace', '.')
    with ExitStack() as stack:
        current = Path('/')
        try:
            descriptor = os.open('/', DIRECTORY_FLAGS)
        except OSError as error:
            raise filesystem_error(resource, 'open', error=error) from None
        stack.enter_context(closing_descriptor(descriptor, display_resource(resource.kind)))
        check_metadata(descriptor_stat(descriptor, resource), resource,
                       directory=True, private=False, ancestor=True)
        for name in path.absolute().parts[1:]:
            current /= name
            selected = resource if current == path.absolute() else display_resource(resource.kind)
            try:
                info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                check_metadata(info, selected, directory=True, private=False, ancestor=True)
                child = os.open(name, DIRECTORY_FLAGS, dir_fd=descriptor)
            except OSError as error:
                raise filesystem_error(selected, 'open', error=error) from None
            stack.enter_context(closing_descriptor(child, selected))
            if not os.path.samestat(info, descriptor_stat(child, selected)):
                raise filesystem_error(selected, 'stat', FilesystemDetail(code='path_changed'))
            descriptor = child
        check_metadata(descriptor_stat(descriptor, resource), resource,
                       directory=True, private=False)
        yield descriptor


def make_directory(
    parent: int, name: str, resource: DiagnosticResource | None = None,
) -> bool:
    resource = resource if resource is not None else ctrl_resource(name)
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
    except FileExistsError:
        return False
    except OSError as error:
        raise filesystem_error(resource, 'mkdir', error=error) from None
    try:
        os.fsync(parent)
    except OSError as error:
        raise filesystem_error(parent_resource(resource), 'fsync', error=error) from None
    return True


@contextmanager
def private_directory(
    parent: int, name: str, *, resource: DiagnosticResource | None = None,
) -> Iterator[int]:
    selected = resource if resource is not None else ctrl_resource(name)
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except OSError as error:
        raise filesystem_error(selected, 'lstat', error=error) from None
    check_metadata(info, selected, directory=True)
    try:
        descriptor = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
    except OSError as error:
        raise filesystem_error(selected, 'open', error=error) from None
    with closing_descriptor(descriptor, selected):
        try:
            check_metadata(os.fstat(descriptor), selected, directory=True)
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if (not os.path.samestat(info, current)
                    or not os.path.samestat(info, os.fstat(descriptor))):
                raise filesystem_error(selected, 'stat', FilesystemDetail(code='path_changed'))
        except OSError as error:
            raise filesystem_error(selected, 'stat', error=error) from None
        yield descriptor


@contextmanager
def private_descriptor(
    directory: int, name: str, *, create: bool = False, optional: bool = False,
    resource: DiagnosticResource | None = None,
) -> Iterator[int]:
    selected = resource if resource is not None else ctrl_resource(name)
    try:
        descriptor = os.open(name, FILE_FLAGS | (os.O_RDWR | os.O_CREAT if create else os.O_RDONLY),
                             0o600, dir_fd=directory)
    except OSError as error:
        if optional and isinstance(error, FileNotFoundError):
            raise
        if error.errno == errno.ELOOP:
            raise filesystem_error(selected, 'open', FilesystemDetail(
                code='path_symlink', expected_kind='regular', actual_kind='symlink'),
                                   error=error) from None
        raise filesystem_error(selected, 'open', error=error) from None
    with closing_descriptor(descriptor, selected):
        try:
            info = os.fstat(descriptor)
            check_metadata(info, selected)
            current = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not os.path.samestat(info, current):
                raise filesystem_error(selected, 'stat', FilesystemDetail(code='path_changed'))
        except OSError as error:
            raise filesystem_error(selected, 'stat', error=error) from None
        yield descriptor


def require_identity(
    descriptor: int, expected: FileIdentity, resource: DiagnosticResource | None = None,
) -> None:
    selected = resource if resource is not None else display_resource('controller_directory')
    current = descriptor_identity(descriptor, selected)
    if current != expected:
        raise filesystem_error(selected, 'stat', FilesystemDetail(code='path_changed'),
                               category='binding')


def descriptor_identity(descriptor: int, resource: DiagnosticResource) -> FileIdentity:
    return file_identity(descriptor_stat(descriptor, resource))


def descriptor_stat(descriptor: int, resource: DiagnosticResource) -> os.stat_result:
    try:
        return os.fstat(descriptor)
    except OSError as error:
        raise filesystem_error(resource, 'stat', error=error, category='binding') from None


def sync_descriptor(descriptor: int, resource: DiagnosticResource) -> None:
    try:
        os.fsync(descriptor)
    except OSError as error:
        raise filesystem_error(resource, 'fsync', error=error, category='publication') from None
