import fcntl
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.ctrl_diagnostics import RecordDetail
from relay_engine.domain.ctrl_state import (
    ControllerRecord,
    CtrlChild,
    CtrlIntent,
    CtrlSettings,
    CtrlState,
    CtrlStopRequest,
)
from relay_engine.domain.ctrl_values import (
    CtrlBusy,
    CtrlError,
    Identifier,
    LocalPath,
    LockKind,
    WorkspaceBinding,
)
from relay_engine.domain.runtime_status import FileIdentity
from relay_engine.infrastructure.ctrl_fs_diagnostics import (
    binding_error,
    ctrl_resource,
    display_resource,
    filesystem_error,
    record_error,
)
from relay_engine.infrastructure.ctrl_records import RECORD_NAMES, publish_record, read_record
from relay_engine.infrastructure.ctrl_security import (
    descriptor_identity,
    make_directory,
    private_descriptor,
    private_directory,
    require_identity,
    sync_descriptor,
    workspace_directory,
)


@dataclass(slots=True)
class CtrlLock:
    """Scoped lock capability; active changes on close. Close never unlocks inherited copies."""

    kind: LockKind
    launch_id: str | None
    descriptor: int
    identity: FileIdentity
    directory_identity: FileIdentity
    active: bool = True

    def check(self, directory: int) -> None:
        resource = ctrl_resource(f'{self.kind}.lock', self.launch_id)
        if not self.active:
            raise binding_error(resource, 'lock')
        require_identity(directory, self.directory_identity, ctrl_resource(
            'notify_bot_ctrl' if self.launch_id is None else '', self.launch_id))
        require_identity(self.descriptor, self.identity, resource)
        with private_descriptor(directory, f'{self.kind}.lock', resource=resource) as current:
            require_identity(current, self.identity, resource)


@dataclass(frozen=True, slots=True)
class CtrlFiles:
    workspace: WorkspaceBinding
    directory_identity: FileIdentity

    @contextmanager
    def _directory(self, launch_id: str | None = None) -> Iterator[int]:
        with ExitStack() as stack:
            try:
                workspace = stack.enter_context(workspace_directory(Path(self.workspace.path)))
                require_identity(workspace, self.workspace.identity,
                                 display_resource('workspace', '.'))
                runtime = stack.enter_context(private_directory(workspace, 'runtime'))
                root = stack.enter_context(private_directory(runtime, 'notify_bot_ctrl'))
                require_identity(root, self.directory_identity, ctrl_resource('notify_bot_ctrl'))
                if launch_id is None:
                    directory = root
                else:
                    TypeAdapter(Identifier).validate_python(launch_id, strict=True)
                    launches = stack.enter_context(private_directory(root, 'launches'))
                    directory = stack.enter_context(private_directory(
                        launches, launch_id, resource=ctrl_resource('', launch_id)))
            except ValidationError:
                raise binding_error(ctrl_resource('', launch_id), 'ownership') from None
            yield directory

    @contextmanager
    def lock(
        self, kind: LockKind = 'controller', *, launch_id: str | None = None,
    ) -> Iterator[CtrlLock | CtrlBusy]:
        if (kind == 'reservation') != (launch_id is not None):
            raise binding_error(ctrl_resource(f'{kind}.lock', launch_id), 'lock')
        with self._directory(launch_id) as directory, ExitStack() as stack:
            try:
                descriptor = stack.enter_context(private_descriptor(
                    directory, f'{kind}.lock', resource=ctrl_resource(f'{kind}.lock', launch_id)))
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                busy = True
            except OSError as error:
                raise filesystem_error(ctrl_resource(f'{kind}.lock', launch_id), 'lock',
                                       error=error, category='lock') from None
            else:
                busy = False
            if busy:
                yield CtrlBusy(kind)
                return
            resource = ctrl_resource(f'{kind}.lock', launch_id)
            lock = CtrlLock(kind, launch_id, descriptor, descriptor_identity(descriptor, resource),
                            descriptor_identity(directory, ctrl_resource('notify_bot_ctrl')))
            try:
                lock.check(directory)
                yield lock
            finally:
                lock.active = False

    def read[T: ControllerRecord](
        self, model: type[T], *, launch_id: str | None = None,
    ) -> T | None:
        if (model in (CtrlSettings, CtrlState)) != (launch_id is None):
            raise binding_error(ctrl_resource(RECORD_NAMES[model], launch_id))
        with self._directory(launch_id) as directory:
            resource = ctrl_resource(RECORD_NAMES[model], launch_id)
            record = read_record(directory, model, resource=resource)
            if record is not None:
                if record.workspace != self.workspace:
                    raise record_error(resource, 'validate',
                                       RecordDetail(code='record_binding_mismatch'),
                                       category='workspace')
                match record:
                    case CtrlIntent() | CtrlChild() | CtrlStopRequest():
                        if record.launch_id != launch_id:
                            raise record_error(resource, 'validate',
                                               RecordDetail(code='record_binding_mismatch'),
                                               category='binding')
                    case CtrlSettings() | CtrlState():
                        return record
                    case unreachable:
                        assert_never(unreachable)
            return record

    def _check_writer(self, record: ControllerRecord, lock: CtrlLock) -> str | None:
        required: LockKind
        match record:
            case CtrlSettings() | CtrlState():
                launch_id = None
                required = 'controller'
            case CtrlIntent() | CtrlStopRequest():
                launch_id = record.launch_id
                required = 'controller'
            case CtrlChild():
                launch_id = record.launch_id
                required = 'reservation'
            case unknown_record:
                assert_never(unknown_record)
        if record.workspace != self.workspace:
            raise binding_error(ctrl_resource(RECORD_NAMES[type(record)], launch_id), 'workspace')
        if lock.kind != required or (lock.launch_id is not None and lock.launch_id != launch_id):
            raise binding_error(ctrl_resource(f'{lock.kind}.lock', lock.launch_id), 'lock')
        with self._directory(lock.launch_id) as directory:
            lock.check(directory)
        return launch_id

    def write(self, record: ControllerRecord, lock: CtrlLock) -> None:
        launch_id = self._check_writer(record, lock)
        with self._directory(launch_id) as directory:
            def check() -> None:
                self._check_writer(record, lock)
                with self._directory(launch_id) as current:
                    require_identity(current, descriptor_identity(
                        directory, ctrl_resource('notify_bot_ctrl')))
                self.read(type(record), launch_id=launch_id)

            check()
            publish_record(directory, record, check)

    def create_launch(self, launch_id: str, lock: CtrlLock) -> None:
        if lock.kind != 'controller':
            raise binding_error(ctrl_resource('controller.lock'), 'lock')
        try:
            TypeAdapter(Identifier).validate_python(launch_id, strict=True)
            with self._directory() as root:
                lock.check(root)
                with private_directory(root, 'launches') as launches:
                    if not make_directory(launches, launch_id, ctrl_resource('', launch_id)):
                        raise binding_error(ctrl_resource('', launch_id))
                    with private_directory(launches, launch_id,
                                           resource=ctrl_resource('', launch_id)) as directory:
                        resource = ctrl_resource('reservation.lock', launch_id)
                        with private_descriptor(directory, 'reservation.lock', create=True,
                                                resource=resource) as fd:
                            sync_descriptor(fd, resource)
                        sync_descriptor(directory, ctrl_resource('', launch_id))
        except ValidationError:
            raise binding_error(ctrl_resource('', launch_id)) from None


@contextmanager
def open_ctrl_files(workspace: Path, *, create: bool = False) -> Iterator[CtrlFiles]:
    """Pin one workspace; create only private controller storage, never engine files."""
    with ExitStack() as stack:
        try:
            path = TypeAdapter(LocalPath).validate_python(str(workspace.absolute()), strict=True)
            selected = stack.enter_context(workspace_directory(Path(path)))
            binding = WorkspaceBinding(path=path, identity=descriptor_identity(
                selected, display_resource('workspace', '.')))
            if create:
                make_directory(selected, 'runtime')
            runtime = stack.enter_context(private_directory(selected, 'runtime'))
            fresh = make_directory(runtime, 'notify_bot_ctrl') if create else False
            directory = stack.enter_context(private_directory(runtime, 'notify_bot_ctrl'))
            if fresh:
                make_directory(directory, 'launches')
            with private_directory(directory, 'launches'):
                for name in ('controller.lock', 'history.lock'):
                    with private_descriptor(directory, name, create=fresh) as descriptor:
                        if fresh:
                            sync_descriptor(descriptor, ctrl_resource(name))
                if fresh:
                    sync_descriptor(directory, ctrl_resource('notify_bot_ctrl'))
            files = CtrlFiles(binding, descriptor_identity(
                directory, ctrl_resource('notify_bot_ctrl')))
        except (ValueError, ValidationError):
            raise record_error(display_resource('workspace'), 'validate',
                               RecordDetail(code='record_invalid_schema'),
                               category='ownership') from None
        yield files


@contextmanager
def open_existing_ctrl_files(workspace: Path) -> Iterator[CtrlFiles | None]:
    """Discover existing storage without creating entries or treating unsafe paths as absent."""
    with ExitStack() as stack:
        try:
            path = TypeAdapter(LocalPath).validate_python(str(workspace.absolute()), strict=True)
            selected = stack.enter_context(workspace_directory(Path(path)))
            try:
                runtime = stack.enter_context(private_directory(selected, 'runtime'))
                directory = stack.enter_context(private_directory(runtime, 'notify_bot_ctrl'))
            except CtrlError as error:
                if error.diagnostic is None or error.diagnostic.code != 'path_missing':
                    raise
                files = None
            else:
                files = stack.enter_context(open_ctrl_files(Path(path)))
                require_identity(selected, files.workspace.identity,
                                 display_resource('workspace', '.'))
                require_identity(directory, files.directory_identity,
                                 ctrl_resource('notify_bot_ctrl'))
        except (ValueError, ValidationError):
            raise record_error(display_resource('workspace'), 'validate',
                               RecordDetail(code='record_invalid_schema'),
                               category='ownership') from None
        yield files
