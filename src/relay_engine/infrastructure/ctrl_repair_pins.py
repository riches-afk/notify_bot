import fcntl
import os
from dataclasses import dataclass
from pathlib import Path
from stat import S_IMODE, S_ISDIR, S_ISLNK, S_ISREG, S_ISVTX
from typing import Final, assert_never

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    DisplayPath,
    FileKind,
    FilesystemDetail,
    normalize_os_cause,
)
from relay_engine.domain.ctrl_diagnostics_codes import DiagnosticOperation, FilesystemCode
from relay_engine.domain.ctrl_repair import FileEvidence
from relay_engine.domain.ctrl_values import CtrlError, LocalPath
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.runtime_files import DIRECTORY_FLAGS, FILE_FLAGS, file_identity

ROOT: Final = 'runtime/notify_bot_ctrl'


def evidence(info: os.stat_result) -> FileEvidence:
    kind: FileKind = 'other'
    if S_ISDIR(info.st_mode):
        kind = 'directory'
    if S_ISREG(info.st_mode):
        kind = 'regular'
    if S_ISLNK(info.st_mode):
        kind = 'symlink'
    return FileEvidence(identity=file_identity(info), uid=info.st_uid, kind=kind,
                        mode=S_IMODE(info.st_mode), links=info.st_nlink, size=info.st_size,
                        modified_ns=info.st_mtime_ns, changed_ns=info.st_ctime_ns)


def refusal(path: str, code: FilesystemCode, observed: FileEvidence | None = None) -> CtrlError:
    detail = FilesystemDetail(
        code=code, actual_kind=None if observed is None else observed.kind,
        actual_mode=None if observed is None else observed.mode,
        expected_uid=os.geteuid(), actual_uid=None if observed is None else observed.uid,
        link_count=None if observed is None else observed.links,
    )
    return CtrlError('ownership', diagnostic=CtrlDiagnostic(
        stage='controller', operation='inspect',
        resource=DiagnosticResource(kind='workspace', path=path), detail=detail,
        next_action='inspect_permissions'))


def os_failure(path: str, operation: DiagnosticOperation, error: OSError) -> CtrlError:
    return CtrlError('ownership', diagnostic=CtrlDiagnostic(
        stage='controller', operation=operation,
        resource=DiagnosticResource(kind='workspace', path=path),
        detail=FilesystemDetail(code='filesystem_failed'), os_cause=normalize_os_cause(error),
        next_action='inspect_permissions'))


@dataclass(slots=True)
class Pin:
    """Mutable observations advance only after this executor's own recorded mutations."""

    path: str
    descriptor: int
    parent: int | None
    name: str
    observed: FileEvidence
    ancestor: bool = False


class Pins:
    """Own all no-follow descriptors and admission flocks through the caller's confirmation."""

    def __init__(self) -> None:
        self.held: list[Pin] = []
        self.descriptors: list[tuple[str, int]] = []
        self.nodes: dict[str, Pin] = {}
        self.listings: dict[str, tuple[str, ...]] = {}
        self.path = '.'
        self.operation: DiagnosticOperation = 'inspect'

    def workspace(self, workspace: Path) -> None:
        path = TypeAdapter(LocalPath).validate_python(str(workspace.absolute()), strict=True)
        self.operation = 'open'
        descriptor = os.open('/', DIRECTORY_FLAGS)
        self.descriptors.append(('.', descriptor))
        root = Pin('.', descriptor, None, '/', evidence(os.fstat(descriptor)), True)
        self.held.append(root)
        parent = root
        for name in Path(path).parts[1:]:
            parent = self.open_child(parent, name)
            parent.ancestor = True
            info = parent.observed
            sticky = info.uid == 0 and bool(info.mode & S_ISVTX)
            if info.uid not in (0, os.geteuid()):
                raise refusal('.', 'path_owner_mismatch', info)
            if info.mode & 0o022 and not sticky:
                raise refusal('.', 'path_mode_mismatch', info)
        if parent.observed.uid != os.geteuid():
            raise refusal('.', 'path_owner_mismatch', parent.observed)
        if parent.observed.mode & 0o022:
            raise refusal('.', 'path_mode_mismatch', parent.observed)
        self.nodes['.'] = parent

    def open_child(self, parent: Pin, name: str, *, directory: bool = True) -> Pin:
        self.operation = 'lstat'
        before = evidence(os.stat(name, dir_fd=parent.descriptor, follow_symlinks=False))
        match before.kind:
            case 'symlink':
                raise refusal(self.path, 'path_symlink', before)
            case 'directory':
                if not directory:
                    raise refusal(self.path, 'path_type_mismatch', before)
            case 'regular':
                if directory:
                    raise refusal(self.path, 'path_type_mismatch', before)
                if before.links != 1:
                    raise refusal(self.path, 'path_hardlinked', before)
            case 'other' | 'missing':
                raise refusal(self.path, 'path_type_mismatch', before)
            case unreachable:
                assert_never(unreachable)
        self.operation = 'open'
        try:
            descriptor = os.open(name, DIRECTORY_FLAGS if directory else FILE_FLAGS | os.O_RDONLY,
                                 dir_fd=parent.descriptor)
        except FileNotFoundError:
            raise refusal(self.path, 'path_changed', before) from None
        self.descriptors.append((self.path, descriptor))
        pin = Pin(self.path, descriptor, parent.descriptor, name, before)
        self.held.append(pin)
        if evidence(os.fstat(descriptor)) != before:
            raise refusal(self.path, 'path_changed', before)
        return pin

    def capture(self, path: str, *, directory: bool = True) -> Pin | None:
        try:
            TypeAdapter(DisplayPath).validate_python(path, strict=True)
        except (ValueConstraintError, ValidationError):
            raise refusal('.', 'path_type_mismatch') from None
        self.path = path
        parent_path, _, name = path.rpartition('/')
        parent = self.nodes.get(parent_path or '.')
        if parent is None:
            return None
        try:
            pin = self.open_child(parent, name, directory=directory)
        except FileNotFoundError:
            return None
        if pin.observed.uid != os.geteuid():
            raise refusal(path, 'path_owner_mismatch', pin.observed)
        self.nodes[path] = pin
        return pin

    def listing(self, path: str) -> tuple[str, ...]:
        self.path, self.operation = path, 'read'
        names = tuple(sorted(os.listdir(self.nodes[path].descriptor)))
        self.listings[path] = names
        return names

    def lock(self, pin: Pin) -> None:
        self.path, self.operation = pin.path, 'lock'
        fcntl.flock(pin.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def changed_mode(self, pin: Pin, mode: int) -> None:
        current = evidence(os.fstat(pin.descriptor))
        expected = pin.observed.model_copy(update={'mode': mode, 'changed_ns': current.changed_ns})
        if current != expected:
            raise refusal(pin.path, 'path_changed', current)
        pin.observed = current

    def changed_directory(self, pin: Pin) -> None:
        current = evidence(os.fstat(pin.descriptor))
        expected = pin.observed.model_copy(update={
            'size': current.size, 'links': current.links,
            'modified_ns': current.modified_ns, 'changed_ns': current.changed_ns})
        if current != expected:
            raise refusal(pin.path, 'path_changed', current)
        pin.observed = current

    def check(self) -> None:
        for pin in self.held:
            self.path, self.operation = pin.path, 'stat'
            info = os.fstat(pin.descriptor)
            current = evidence(info)
            if pin.parent is not None:
                selected = evidence(os.stat(pin.name, dir_fd=pin.parent, follow_symlinks=False))
                if selected != current:
                    raise refusal(pin.path, 'path_changed', selected)
            if pin.ancestor or S_ISDIR(info.st_mode):
                current = current.model_copy(update={
                    'links': pin.observed.links, 'size': pin.observed.size,
                    'modified_ns': pin.observed.modified_ns, 'changed_ns': pin.observed.changed_ns})
            if current != pin.observed:
                raise refusal(pin.path, 'path_changed', current)
        for path, names in self.listings.items():
            self.path, self.operation = path, 'read'
            if tuple(sorted(os.listdir(self.nodes[path].descriptor))) != names:
                raise refusal(path, 'path_changed')

    def close(self) -> CtrlError | None:
        failure = None
        for path, descriptor in reversed(self.descriptors):
            try:
                os.close(descriptor)
            except OSError as error:
                if failure is None:
                    failure = os_failure(path, 'close', error)
        return failure
