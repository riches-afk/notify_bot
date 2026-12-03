import json
import os
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from stat import S_IMODE, S_ISDIR

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix_deletion import MatrixDeletionError
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.matrix_storage import (
    MatrixClientId,
    MatrixStorageLayout,
    is_matrix_credential_name,
    parse_matrix_client_id,
)
from relay_engine.domain.runtime_status import FileIdentity, RuntimeStateError
from relay_engine.infrastructure.matrix_storage import MatrixRootLease
from relay_engine.infrastructure.matrix_yaml import MatrixYamlCapture
from relay_engine.infrastructure.runtime_files import file_identity, parent_directory, private_file


@dataclass(frozen=True, slots=True)
class MatrixFileEntry:
    relative_path: str
    metadata: tuple[int, ...]
    content_digest: str | None
    is_directory: bool


@dataclass(frozen=True, slots=True)
class MatrixFileManifest:
    root_path: Path
    client_id: MatrixClientId
    root_identity: FileIdentity
    credential_identity: FileIdentity
    crypto_identity: FileIdentity
    entries: tuple[MatrixFileEntry, ...]

    @property
    def digest(self) -> str:
        anchors = (self.root_identity, self.credential_identity, self.crypto_identity)
        raw = json.dumps((str(self.root_path), self.client_id,
                          tuple((item.device, item.inode) for item in anchors),
                          tuple((item.relative_path, item.metadata, item.content_digest,
                                 item.is_directory) for item in self.entries)),
                         separators=(',', ':'))
        return sha256(raw.encode()).hexdigest()


def validate_matrix_deletion_paths(
    layout: MatrixStorageLayout, client_id: MatrixClientId, capture: MatrixYamlCapture,
) -> Path:
    """Reject protected namespace intersections before creating inbox ownership files."""
    selected = MatrixStorageLayout(Path(os.path.abspath(layout.base_path)))
    database = Path(os.path.abspath(capture.document.config.storage.sqlite_path))
    credential = selected.credential_path(client_id)
    namespaces = (selected.crypto_store_path(client_id), credential)
    protected = (
        Path(os.path.abspath(capture.path)), database,
        database.with_name(f'{database.name}-wal'), database.with_name(f'{database.name}-shm'),
        database.with_name(f'.{database.name}.runtime'),
    )
    for path in protected:
        if (any(path.is_relative_to(namespace) or namespace.is_relative_to(path)
                for namespace in namespaces)
                or any(ancestor.parent == credential.parent
                       and is_matrix_credential_name(client_id, ancestor.name)
                       for ancestor in (path, *path.parents))):
            raise MatrixDeletionError(client_id, 'protected')
    return database


def _metadata(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _private_directory(info: os.stat_result) -> None:
    if not S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or S_IMODE(info.st_mode) != 0o700:
        raise MatrixStorageError('filesystem')


def _anchor(path: Path) -> FileIdentity:
    with parent_directory(path / '.metadata') as directory:
        info = os.fstat(directory)
        _private_directory(info)
        return file_identity(info)


def _capture_tree(root: Path, path: Path) -> tuple[MatrixFileEntry, ...]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ()
    relative = path.relative_to(root).as_posix()
    if S_ISDIR(info.st_mode):
        _private_directory(info)
        with parent_directory(path / '.metadata') as directory:
            if _metadata(info) != _metadata(os.fstat(directory)):
                raise MatrixStorageError('changed')
            children = tuple(entry for name in sorted(os.listdir(directory))
                             for entry in _capture_tree(root, path / name))
            if _metadata(info) != _metadata(os.fstat(directory)):
                raise MatrixStorageError('changed')
        return (MatrixFileEntry(relative, _metadata(info), None, True), *children)
    with parent_directory(path) as parent, private_file(parent, path.name) as descriptor:
        if _metadata(info) != _metadata(os.fstat(descriptor)):
            raise MatrixStorageError('changed')
        content = sha256()
        while chunk := os.read(descriptor, 65_536):
            content.update(chunk)
        if _metadata(info) != _metadata(os.fstat(descriptor)):
            raise MatrixStorageError('changed')
    return (MatrixFileEntry(relative, _metadata(info), content.hexdigest(), False),)


def capture_matrix_files(lease: MatrixRootLease, client_id: MatrixClientId) -> MatrixFileManifest:
    """Freeze only the exact identity namespace for a caller-owned confirmation preview."""
    lease.check(exclusive=True)
    try:
        client_id = parse_matrix_client_id(client_id)
    except ValueConstraintError:
        raise MatrixStorageError('binding') from None
    root = lease.layout.base_path
    try:
        credential_identity = _anchor(root / 'credential')
        crypto_identity = _anchor(root / 'crypto')
        with parent_directory(lease.layout.credential_path(client_id)) as credentials:
            names = sorted(name for name in os.listdir(credentials)
                           if is_matrix_credential_name(client_id, name))
        entries = tuple(entry for name in names
                        for entry in _capture_tree(root, root / 'credential' / name))
        if any(entry.is_directory for entry in entries):
            raise MatrixStorageError('filesystem')
        entries += _capture_tree(root, lease.layout.crypto_store_path(client_id))
        crypto_root = f'crypto/{client_id}'
        if any(entry.relative_path == crypto_root and not entry.is_directory for entry in entries):
            raise MatrixStorageError('filesystem')
        lease.check(exclusive=True)
        if (credential_identity != _anchor(root / 'credential')
                or crypto_identity != _anchor(root / 'crypto')):
            raise MatrixStorageError('changed')
        return MatrixFileManifest(root, client_id, file_identity(os.fstat(lease.directory)),
                                  credential_identity, crypto_identity, entries)
    except (OSError, RuntimeStateError):
        raise MatrixStorageError('filesystem') from None


def cleanup_matrix_files(lease: MatrixRootLease, manifest: MatrixFileManifest) -> None:
    """Revalidate the complete preview, then remove data, per-ID locks, and empty ID dirs."""
    lease.check(exclusive=True)
    if manifest.root_path != lease.layout.base_path:
        raise MatrixStorageError('binding')
    if not any(item.client_id == manifest.client_id for item in lease.read().pending_deletions):
        raise MatrixStorageError('retired')
    if capture_matrix_files(lease, manifest.client_id) != manifest:
        raise MatrixStorageError('changed')
    locks = (f'credential/.{manifest.client_id}.json.onboarding.lock',
             f'crypto/{manifest.client_id}/owner.lock')
    files = tuple(entry for entry in manifest.entries if not entry.is_directory)
    ordered = (tuple(entry for entry in files if entry.relative_path not in locks)
               + tuple(entry for entry in files if entry.relative_path in locks)
               + tuple(sorted((entry for entry in manifest.entries if entry.is_directory),
                              key=lambda entry: len(Path(entry.relative_path).parts),
                              reverse=True)))
    try:
        for entry in ordered:
            lease.check(exclusive=True)
            path = manifest.root_path / entry.relative_path
            with parent_directory(path) as parent:
                current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                if entry.is_directory:
                    _private_directory(current)
                    if file_identity(current) != FileIdentity(entry.metadata[0], entry.metadata[1]):
                        raise MatrixStorageError('changed')
                    os.rmdir(path.name, dir_fd=parent)
                else:
                    if _metadata(current) != entry.metadata:
                        raise MatrixStorageError('changed')
                    os.unlink(path.name, dir_fd=parent)
                os.fsync(parent)
    except (OSError, RuntimeStateError):
        raise MatrixStorageError('filesystem') from None
