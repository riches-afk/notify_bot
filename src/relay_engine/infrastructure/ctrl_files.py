import fcntl
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

from pydantic import TypeAdapter, ValidationError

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
from relay_engine.infrastructure.ctrl_records import publish_record, read_record
from relay_engine.infrastructure.ctrl_security import (
    make_directory,
    private_descriptor,
    private_directory,
    require_identity,
    workspace_directory,
)
from relay_engine.infrastructure.runtime_files import file_identity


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
        if not self.active:
            raise CtrlError('lock')
        try:
            require_identity(directory, self.directory_identity)
            require_identity(self.descriptor, self.identity)
            with private_descriptor(directory, f'{self.kind}.lock') as current:
                require_identity(current, self.identity)
        except OSError:
            raise CtrlError('lock') from None


@dataclass(frozen=True, slots=True)
class CtrlFiles:
    workspace: WorkspaceBinding
    directory_identity: FileIdentity

    @contextmanager
    def _directory(self, launch_id: str | None = None) -> Iterator[int]:
        with ExitStack() as stack:
            try:
                workspace = stack.enter_context(workspace_directory(Path(self.workspace.path)))
                require_identity(workspace, self.workspace.identity)
                runtime = stack.enter_context(private_directory(workspace, 'runtime'))
                root = stack.enter_context(private_directory(runtime, 'notify_bot_ctrl'))
                require_identity(root, self.directory_identity)
                if launch_id is None:
                    directory = root
                else:
                    TypeAdapter(Identifier).validate_python(launch_id, strict=True)
                    launches = stack.enter_context(private_directory(root, 'launches'))
                    directory = stack.enter_context(private_directory(launches, launch_id))
            except (OSError, ValidationError):
                raise CtrlError('ownership') from None
            yield directory

    @contextmanager
    def lock(
        self, kind: LockKind = 'controller', *, launch_id: str | None = None,
    ) -> Iterator[CtrlLock | CtrlBusy]:
        if (kind == 'reservation') != (launch_id is not None):
            raise CtrlError('lock')
        with self._directory(launch_id) as directory, ExitStack() as stack:
            try:
                descriptor = stack.enter_context(private_descriptor(directory, f'{kind}.lock'))
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield CtrlBusy(kind)
                return
            except OSError:
                raise CtrlError('lock') from None
            lock = CtrlLock(kind, launch_id, descriptor, file_identity(os.fstat(descriptor)),
                            file_identity(os.fstat(directory)))
            try:
                lock.check(directory)
                yield lock
            finally:
                lock.active = False

    def read[T: ControllerRecord](
        self, model: type[T], *, launch_id: str | None = None,
    ) -> T | None:
        if (model in (CtrlSettings, CtrlState)) != (launch_id is None):
            raise CtrlError('binding')
        with self._directory(launch_id) as directory:
            record = read_record(directory, model)
            if record is not None:
                if record.workspace != self.workspace:
                    raise CtrlError('workspace')
                match record:
                    case CtrlIntent() | CtrlChild() | CtrlStopRequest():
                        if record.launch_id != launch_id:
                            raise CtrlError('binding')
                    case CtrlSettings() | CtrlState():
                        return record
                    case unreachable:
                        assert_never(unreachable)
            return record

    def _check_writer(self, record: ControllerRecord, lock: CtrlLock) -> str | None:
        if record.workspace != self.workspace:
            raise CtrlError('workspace')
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
        if lock.kind != required or (lock.launch_id is not None and lock.launch_id != launch_id):
            raise CtrlError('lock')
        with self._directory(lock.launch_id) as directory:
            lock.check(directory)
        return launch_id

    def write(self, record: ControllerRecord, lock: CtrlLock) -> None:
        launch_id = self._check_writer(record, lock)
        with self._directory(launch_id) as directory:
            def check() -> None:
                self._check_writer(record, lock)
                with self._directory(launch_id) as current:
                    require_identity(current, file_identity(os.fstat(directory)))
                self.read(type(record), launch_id=launch_id)

            check()
            publish_record(directory, record, check)

    def create_launch(self, launch_id: str, lock: CtrlLock) -> None:
        if lock.kind != 'controller':
            raise CtrlError('lock')
        try:
            TypeAdapter(Identifier).validate_python(launch_id, strict=True)
            with self._directory() as root:
                lock.check(root)
                with private_directory(root, 'launches') as launches:
                    if not make_directory(launches, launch_id):
                        raise CtrlError('binding')
                    with private_directory(launches, launch_id) as directory:
                        with private_descriptor(directory, 'reservation.lock', create=True) as fd:
                            os.fsync(fd)
                        os.fsync(directory)
        except ValidationError:
            raise CtrlError('binding') from None
        except OSError:
            raise CtrlError('publication') from None


@contextmanager
def open_ctrl_files(workspace: Path, *, create: bool = False) -> Iterator[CtrlFiles]:
    """Pin one workspace; create only private controller storage, never engine files."""
    with ExitStack() as stack:
        try:
            path = TypeAdapter(LocalPath).validate_python(str(workspace.absolute()), strict=True)
            selected = stack.enter_context(workspace_directory(Path(path)))
            binding = WorkspaceBinding(path=path, identity=file_identity(os.fstat(selected)))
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
                            os.fsync(descriptor)
                if fresh:
                    os.fsync(directory)
            files = CtrlFiles(binding, file_identity(os.fstat(directory)))
        except (OSError, ValueError, ValidationError):
            raise CtrlError('ownership') from None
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
            except FileNotFoundError:
                files = None
            else:
                files = stack.enter_context(open_ctrl_files(Path(path)))
                require_identity(selected, files.workspace.identity)
                require_identity(directory, files.directory_identity)
        except (OSError, ValueError, ValidationError):
            raise CtrlError('ownership') from None
        yield files
