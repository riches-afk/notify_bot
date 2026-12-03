import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import PurePosixPath
from typing import Final, assert_never

from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    FilesystemDetail,
    ObservedEffects,
    RecordDetail,
    normalize_os_cause,
)
from relay_engine.domain.ctrl_diagnostics_codes import (
    DiagnosticOperation,
    DiagnosticStage,
    ResourceKind,
)
from relay_engine.domain.ctrl_values import CtrlError, ErrorCategory

_RESOURCES: Final[dict[str, ResourceKind]] = {
    'settings.json': 'settings_record', 'state.json': 'state_record',
    'intent.json': 'intent_record', 'child.json': 'child_record',
    'stop-request.json': 'stop_record', 'exit.json': 'exit_record',
    'history.jsonl': 'history_record', 'output.log': 'log_file',
    'runtime': 'controller_directory', 'notify_bot_ctrl': 'controller_directory',
    'launches': 'launch_directory',
}


def display_resource(kind: ResourceKind, path: str | None = None) -> DiagnosticResource:
    if path is not None:
        parsed = PurePosixPath(path)
        if (len(path) > 512 or not re.fullmatch(r'[A-Za-z0-9_./ -]+', path)
                or parsed.is_absolute() or str(parsed) != path or '..' in parsed.parts):
            path = None
    return DiagnosticResource(kind=kind, path=path)


def ctrl_resource(name: str, launch_id: str | None = None) -> DiagnosticResource:
    kind = _RESOURCES.get(name, 'lock_file' if name.endswith('.lock') else 'launch_directory')
    root = 'runtime/notify_bot_ctrl'
    path: str | None
    if name == 'runtime':
        path = 'runtime'
    elif name == 'notify_bot_ctrl':
        path = root
    elif launch_id is not None:
        path = f'{root}/launches/{launch_id}' + (f'/{name}' if name else '')
    else:
        path = f'{root}/{name}' if name in _RESOURCES or name.endswith('.lock') else None
    return display_resource(kind, path)


def resource_stage(resource: DiagnosticResource) -> DiagnosticStage:
    match resource.kind:
        case 'workspace':
            return 'workspace'
        case 'settings_record':
            return 'settings'
        case 'history_record' | 'history_directory':
            return 'history'
        case 'log_file':
            return 'logs'
        case 'intent_record':
            return 'intent'
        case 'child_record':
            return 'registration'
        case 'stop_record':
            return 'stop'
        case 'exit_record':
            return 'observation'
        case 'config_file' | 'database' | 'database_directory':
            return 'configuration'
        case ('controller_directory' | 'launch_directory' | 'lock_file' | 'state_record'
              | 'interpreter' | 'process' | 'procfs'
              | 'reservation' | 'terminal' | 'observation'):
            return 'controller'
        case unreachable:
            assert_never(unreachable)


def parent_resource(resource: DiagnosticResource) -> DiagnosticResource:
    if resource.path is None:
        return display_resource('controller_directory')
    parent = PurePosixPath(resource.path).parent
    kind: ResourceKind = 'controller_directory'
    if parent.parts[:3] == ('runtime', 'notify_bot_ctrl', 'launches'):
        kind = 'launch_directory'
    elif parent == PurePosixPath('.'):
        kind = 'workspace'
    return display_resource(kind, str(parent))


def filesystem_error(
    resource: DiagnosticResource, operation: DiagnosticOperation,
    detail: FilesystemDetail | None = None, *, error: OSError | None = None,
    category: ErrorCategory = 'ownership',
) -> CtrlError:
    if detail is None:
        detail = FilesystemDetail(code='path_missing' if isinstance(error, FileNotFoundError)
                                  else 'filesystem_failed')
    return CtrlError(category, diagnostic=CtrlDiagnostic(
        stage=resource_stage(resource), operation=operation, resource=resource, detail=detail,
        os_cause=normalize_os_cause(error) if error is not None else None,
        next_action='prepare_directory' if detail.code == 'path_missing'
        and resource.kind.endswith('directory') else 'inspect_permissions',
    ))


def record_error(
    resource: DiagnosticResource, operation: DiagnosticOperation, detail: RecordDetail, *,
    error: OSError | None = None, effects: ObservedEffects | None = None,
    category: ErrorCategory = 'record', stage: DiagnosticStage | None = None,
) -> CtrlError:
    return CtrlError(category, diagnostic=CtrlDiagnostic(
        stage=stage if stage is not None else resource_stage(resource),
        operation=operation, resource=resource, detail=detail,
        os_cause=normalize_os_cause(error) if error is not None else None,
        effects=effects if effects is not None else ObservedEffects(),
        next_action='preserve_records',
    ))


def binding_error(resource: DiagnosticResource, category: ErrorCategory = 'binding') -> CtrlError:
    return record_error(resource, 'validate', RecordDetail(code='record_binding_mismatch'),
                        category=category)


@contextmanager
def closing_descriptor(descriptor: int, resource: DiagnosticResource) -> Iterator[int]:
    completed = False
    try:
        yield descriptor
        completed = True
    finally:
        primary = None if completed else sys.exception()
        try:
            os.close(descriptor)
        except OSError as error:
            if primary is None:
                raise filesystem_error(
                    resource, 'close', FilesystemDetail(code='filesystem_failed'), error=error,
                ) from None
