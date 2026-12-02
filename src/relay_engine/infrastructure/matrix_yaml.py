import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from stat import S_IMODE
from typing import Self
from uuid import uuid4

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.domain.runtime_status import FileIdentity, RuntimeStateError
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.matrix_yaml_edits import MatrixYamlError as MatrixYamlError
from relay_engine.infrastructure.matrix_yaml_edits import SourceEdits, parse_config
from relay_engine.infrastructure.runtime_files import (
    FILE_FLAGS,
    database_at,
    file_identity,
    parent_directory,
)


@dataclass(frozen=True, slots=True)
class MatrixRegistration:
    client_id: str
    room_env: str
    options: MatrixOptions = field(default_factory=MatrixOptions)
    target_id: str | None = None

    def __post_init__(self) -> None:
        try:
            parse_matrix_client_id(self.client_id)
        except ValueConstraintError:
            raise MatrixYamlError('registration') from None
        if (re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', self.room_env) is None
                or re.fullmatch(r'[A-Za-z0-9_-]+', self.resolved_target_id) is None
                or 'crypto_store_path' in self.options.model_fields_set):
            raise MatrixYamlError('registration')

    @property
    def resolved_target_id(self) -> str:
        return self.target_id if self.target_id is not None else f'matrix_{self.client_id}_room'


@dataclass(frozen=True, slots=True)
class RouteTargetChange:
    route_id: str
    old_target_ids: tuple[str, ...]
    new_target_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MatrixYamlPreview:
    client_id: str
    target_ids: tuple[str, ...]
    routes: tuple[RouteTargetChange, ...] = ()
    client_rate_limit_removed: bool = False
    target_limits_removed: tuple[str, ...] = ()
    registration: MatrixRegistration | None = None
    matrix_inserted: bool = False


@dataclass(frozen=True, slots=True)
class MatrixYamlEdit:
    text: str = field(repr=False)
    preview: MatrixYamlPreview
    original: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class MatrixYamlDocument:
    text: str = field(repr=False)
    config: RelayConfig = field(repr=False)

    @classmethod
    def parse(cls, text: str) -> Self:
        """Read YAML/schema structure without secrets, registry, I/O or full config check."""
        return cls(text, parse_config(text))

    def _editor(self) -> SourceEdits:
        for group in (self.config.clients, self.config.targets, self.config.routes):
            ids = [item.id for item in group]
            if len(ids) != len(set(ids)):
                raise MatrixYamlError('binding')
        return SourceEdits(self.text)

    def prepare_registration(self, registration: MatrixRegistration) -> MatrixYamlEdit:
        editor = self._editor()
        target_id = registration.resolved_target_id
        if (any(client.id == registration.client_id for client in self.config.clients)
                or any(target.id == target_id for target in self.config.targets)):
            raise MatrixYamlError('binding')
        editor.append_root('clients', {
            'id': registration.client_id, 'plugin': 'matrix_e2ee',
            'options': registration.options.model_dump(mode='json', exclude_unset=True),
        })
        editor.append_root('targets', {
            'id': target_id, 'client_id': registration.client_id,
            'destination': {'url_env': registration.room_env},
        })
        matrix_inserted = editor.field(editor.root, 'matrix') is None
        if matrix_inserted:
            editor.append(editor.root, 'matrix: {}')
        preview = MatrixYamlPreview(registration.client_id, (target_id,),
                                    registration=registration, matrix_inserted=matrix_inserted)
        return MatrixYamlEdit(editor.render(), preview, self.text)

    def prepare_deletion(self, client_id: str, *, allow_missing: bool = False) -> MatrixYamlEdit:
        try:
            parse_matrix_client_id(client_id)
        except ValueConstraintError:
            raise MatrixYamlError('binding') from None
        editor = self._editor()
        selected = {i for i, client in enumerate(self.config.clients)
                    if client.id == client_id and client.plugin == 'matrix_e2ee'}
        if (any(client.id == client_id and client.plugin != 'matrix_e2ee'
                for client in self.config.clients) or (len(selected) != 1 and not allow_missing)):
            raise MatrixYamlError('binding')
        targets = tuple(target.id for target in self.config.targets
                        if target.client_id == client_id)
        editor.remove_root('clients', selected)
        editor.remove_root('targets', {i for i, target in enumerate(self.config.targets)
                                       if target.id in targets})
        changes: list[RouteTargetChange] = []
        removed_routes: set[int] = set()
        for i, route in enumerate(self.config.routes):
            remaining = tuple(target for target in route.target_ids if target not in targets)
            if remaining == route.target_ids:
                continue
            changes.append(RouteTargetChange(route.id, route.target_ids, remaining))
            if not remaining:
                removed_routes.add(i)
            else:
                refs = editor.field(editor.items('routes')[i], 'target_ids')
                if refs is None:
                    raise MatrixYamlError('unsafe_yaml')
                editor.remove(refs, {j for j, target in enumerate(route.target_ids)
                                     if target in targets})
        editor.remove_root('routes', removed_routes)
        workers = editor.field(editor.root, 'workers')
        client_limit = client_id in self.config.workers.delivery_client_rate_limits
        target_limits = tuple(target for target in self.config.workers.delivery_target_limits
                              if target in targets)
        if workers is not None:
            for name, keys in (
                ('delivery_client_rate_limits', {client_id} if client_limit else set()),
                ('delivery_target_limits', set(target_limits)),
            ):
                if not keys:
                    continue
                limits = editor.field(workers, name)
                if limits is None:
                    raise MatrixYamlError('unsafe_yaml')
                editor.remove_mapping_keys(limits, keys)
        preview = MatrixYamlPreview(client_id, targets, tuple(changes), client_limit, target_limits)
        return MatrixYamlEdit(editor.render(), preview, self.text)


@dataclass(frozen=True, slots=True)
class MatrixYamlCapture:
    path: Path = field(repr=False)
    document: MatrixYamlDocument = field(repr=False)
    identity: FileIdentity
    parent_identity: FileIdentity
    metadata: os.stat_result = field(repr=False)


def _version(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read(parent: int, name: str) -> tuple[bytes, os.stat_result]:
    identity = database_at(parent, name)
    with os.fdopen(os.open(name, FILE_FLAGS | os.O_RDONLY, dir_fd=parent), 'rb') as stream:
        before = os.fstat(stream.fileno())
        if file_identity(before) != identity:
            raise MatrixYamlError('conflict')
        raw = stream.read()
        after = os.fstat(stream.fileno())
    if (_version(before) != _version(after) or file_identity(after) != identity
            or database_at(parent, name) != identity):
        raise MatrixYamlError('conflict')
    return raw, after


def capture_matrix_yaml(path: Path) -> MatrixYamlCapture:
    """Capture one existing owned regular file without following filesystem aliases."""
    try:
        path = Path(os.path.abspath(path))
        with parent_directory(path) as parent:
            raw, info = _read(parent, path.name)
            document = MatrixYamlDocument.parse(raw.decode('utf-8'))
            return MatrixYamlCapture(path, document, file_identity(info),
                                     file_identity(os.fstat(parent)), info)
    except (OSError, RuntimeStateError, ValueError, UnicodeError):
        raise MatrixYamlError('filesystem') from None


def _check(capture: MatrixYamlCapture) -> None:
    try:
        with parent_directory(capture.path) as parent:
            raw, info = _read(parent, capture.path.name)
            if (file_identity(os.fstat(parent)) != capture.parent_identity
                    or _version(info) != _version(capture.metadata)
                    or raw != capture.document.text.encode('utf-8')):
                raise MatrixYamlError('conflict')
    except (OSError, RuntimeStateError):
        raise MatrixYamlError('conflict') from None


def publish_matrix_yaml(capture: MatrixYamlCapture, edit: MatrixYamlEdit) -> None:
    """Publish under caller-owned root exclusion; POSIX replace cannot CAS arbitrary writers.

    Recheck identity/content after temp fsync; callers must retain exclusion through parent fsync.
    """
    if edit.original != capture.document.text:
        raise MatrixYamlError('conflict')
    published = False
    try:
        with parent_directory(capture.path) as parent:
            _check(capture)
            name = f'.{capture.path.name}.matrix-{uuid4().hex}'
            descriptor = os.open(name, FILE_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                 0o600, dir_fd=parent)
            pending = True
            try:
                with os.fdopen(descriptor, 'wb') as stream:
                    stream.write(edit.text.encode('utf-8'))
                    stream.flush()
                    os.fchown(stream.fileno(), -1, capture.metadata.st_gid)
                    os.fchmod(stream.fileno(), S_IMODE(capture.metadata.st_mode))
                    os.fsync(stream.fileno())
                _check(capture)
                if file_identity(os.fstat(parent)) != capture.parent_identity:
                    raise MatrixYamlError('conflict')
                os.replace(name, capture.path.name, src_dir_fd=parent, dst_dir_fd=parent)
                pending, published = False, True
                os.fsync(parent)
            finally:
                if pending:
                    os.unlink(name, dir_fd=parent)
    except (OSError, RuntimeStateError, UnicodeError):
        raise MatrixYamlError('publication', published=published) from None
