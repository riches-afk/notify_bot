from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, assert_never

from relay_engine.application.ctrl_command_reports import command_failure
from relay_engine.application.ctrl_setup import _repair, continuation_failure
from relay_engine.application.ctrl_syntax import CommandUsageError
from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic, RecordDetail
from relay_engine.domain.ctrl_repair import (
    DatabaseDirectory,
    DirectoryBinding,
    MatrixDirectory,
    RepairRequest,
)
from relay_engine.domain.ctrl_state import CtrlIntent, CtrlState
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.config_capture import capture_configuration
from relay_engine.infrastructure.config_digest import configuration_digest
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_fs_diagnostics import (
    binding_error,
    ctrl_resource,
    display_resource,
    record_error,
)
from relay_engine.infrastructure.ctrl_security import (
    descriptor_identity,
    private_directory,
    require_identity,
    workspace_directory,
)

type SetupKind = Literal['start', 'run', 'matrix', 'reload']
type SetupContinuation = Callable[[], bool]


def _annotate_error(error: CtrlError, reload: bool) -> None:
    if reload:
        from relay_engine.application.ctrl_reload_diagnostics import ReloadDiagnostics

        ReloadDiagnostics().failure(error)


def _same_launch(files: CtrlFiles, state: CtrlState | None, reload: bool = False) -> bool:
    try:
        if files.read(CtrlState) != state:
            raise binding_error(ctrl_resource('state.json'))
    except CtrlError as error:
        _annotate_error(error, reload)
        continuation_failure(error)
        return False
    return True


def _display_path(files: CtrlFiles, path: Path) -> str | None:
    if '..' in path.parts:
        return None
    selected = Path(files.workspace.path) / path
    try:
        relative = str(selected.relative_to(files.workspace.path))
    except ValueError:
        return None
    if relative in ('.', 'runtime'):
        return None
    return display_resource('workspace', relative).path


@dataclass(frozen=True, slots=True)
class ConfigurationPrerequisites:
    files: CtrlFiles
    path: Path = field(repr=False)
    digest: str = field(repr=False)
    request: RepairRequest
    reload: bool = False
    bindings: tuple[DirectoryBinding, ...] = field(default=(), repr=False)

    def annotate(self, diagnostic: CtrlDiagnostic) -> CtrlDiagnostic:
        if self.reload:
            from relay_engine.application.ctrl_reload_diagnostics import ReloadDiagnostics

            return ReloadDiagnostics().annotate(diagnostic)
        return diagnostic

    def verify(self) -> None:
        resource = display_resource('config_file', _display_path(self.files, self.path))
        try:
            current = configuration_digest(self.path)
        except CtrlError as error:
            if error.diagnostic is None:
                raise binding_error(resource) from None
            raise
        if current != self.digest:
            raise binding_error(resource)

    def resume(self) -> bool:
        try:
            self.verify()
            self.probe()
        except CtrlError as error:
            _annotate_error(error, self.reload)
            continuation_failure(error)
            return False
        return True

    def probe(self) -> tuple[DirectoryBinding, ...]:
        bindings: list[DirectoryBinding] = []
        expected = {binding.path: binding.identity for binding in self.bindings}
        with (workspace_directory(Path(self.files.workspace.path)) as workspace,
              ExitStack() as stack):
            require_identity(workspace, self.files.workspace.identity)
            for target in (self.request.database, self.request.matrix):
                match target:
                    case DatabaseDirectory():
                        kind: Literal['database_directory', 'workspace'] = 'database_directory'
                    case MatrixDirectory():
                        kind = 'workspace'
                    case None:
                        continue
                    case unreachable:
                        assert_never(unreachable)
                descriptor = workspace
                prefix = Path()
                for name in Path(target.path).parts:
                    prefix /= name
                    resource = display_resource(kind, str(prefix))
                    descriptor = stack.enter_context(private_directory(
                        descriptor, name, resource=resource))
                    identity = expected.get(str(prefix))
                    if identity is not None:
                        require_identity(descriptor, identity, resource)
                    bindings.append(DirectoryBinding(
                        path=str(prefix), identity=descriptor_identity(descriptor, resource)))
                if target.bound_identity is not None:
                    require_identity(descriptor, target.bound_identity,
                                     display_resource(kind, target.path))
        return tuple(bindings)


def setup_configuration(
    files: CtrlFiles, config: Path | None, kind: SetupKind,
) -> SetupContinuation | None:
    match kind:
        case 'matrix':
            state = None
        case 'start' | 'run' | 'reload':
            state = files.read(CtrlState)
        case unreachable_state:
            assert_never(unreachable_state)
    match kind:
        case 'start':
            preparing_reload = False
            if state is not None and state.phase != 'exited':
                return lambda: _same_launch(files, state)
        case 'reload':
            preparing_reload = True
            if state is None or state.phase == 'exited':
                return lambda: _same_launch(files, state, True)
        case 'run' | 'matrix':
            preparing_reload = False
        case unreachable:
            assert_never(unreachable)
    intent = None if state is None else files.read(CtrlIntent, launch_id=state.launch_id)
    if state is not None and intent is None:
        raise record_error(ctrl_resource('intent.json', state.launch_id), 'read',
                           RecordDetail(code='record_inconsistent'))
    match kind:
        case 'reload':
            if config is None and intent is not None:
                config = Path(intent.config_path)
        case 'start' | 'run' | 'matrix':
            pass
        case unreachable_config:
            assert_never(unreachable_config)
    if config is None:
        raise CommandUsageError()
    path = Path(files.workspace.path) / config
    digest = configuration_digest(path)
    captured = capture_configuration(path)
    database = None
    match kind:
        case 'start' | 'run' | 'reload':
            selected = Path(files.workspace.path) / captured.config.storage.sqlite_path
            parent = _display_path(files, Path(captured.config.storage.sqlite_path).parent)
            if parent is not None:
                database = DatabaseDirectory(
                    path=parent, history_known=intent is not None,
                    bound_identity=(intent.database_parent if intent is not None
                                    and intent.database_path == str(selected) else None),
                )
        case 'matrix':
            pass
        case unreachable_database:
            assert_never(unreachable_database)
    matrix = None
    registered = tuple(client.id for client in captured.config.clients
                       if client.plugin == 'matrix_e2ee')
    if captured.config.matrix is not None:
        root = _display_path(files, Path(captured.config.matrix.base_path))
        if root is not None:
            matrix = MatrixDirectory(path=root, registered_clients=registered,
                                     first_use_authorized=not registered)
    context = ConfigurationPrerequisites(files, path, digest, RepairRequest(
        database=database, matrix=matrix,
        bindings=(DirectoryBinding(path='.', identity=files.workspace.identity),
                  DirectoryBinding(path='runtime/notify_bot_ctrl',
                                   identity=files.directory_identity)),
    ), reload=preparing_reload)
    context.verify()
    try:
        context = replace(context, bindings=context.probe())
    except CtrlError as error:
        _annotate_error(error, preparing_reload)
        command_failure(error)
        if (error.diagnostic is None
                or error.diagnostic.code not in ('path_missing', 'path_mode_mismatch')):
            return None
        result = _repair(Path(files.workspace.path), context.request, context)
        if result is None:
            return None
        context = replace(context, bindings=result.bindings)
    return context.resume if context.resume() else None
