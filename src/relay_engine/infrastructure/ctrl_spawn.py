import fcntl
import os
import subprocess
import sys
from pathlib import Path
from typing import assert_never

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    ProcessDetail,
    RecordDetail,
    normalize_os_cause,
)
from relay_engine.domain.ctrl_diagnostics_codes import DiagnosticOperation, ResourceKind
from relay_engine.domain.ctrl_state import CtrlIntent
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_process_diagnostics import (
    identity_unavailable,
    reservation_diagnostic,
)
from relay_engine.infrastructure.ctrl_security import private_descriptor, workspace_directory
from relay_engine.infrastructure.runtime_files import file_identity
from relay_engine.infrastructure.runtime_identity import process_identity


def inherited_reservation(files: CtrlFiles, launch_id: str, descriptor: int) -> CtrlLock:
    """Validate a passed lock capability; its owner must retain it until OS process exit."""
    try:
        with files._directory(launch_id) as directory:
            with private_descriptor(directory, 'reservation.lock') as current:
                if not os.path.samestat(os.fstat(current), os.fstat(descriptor)):
                    raise CtrlError('binding', diagnostic=reservation_diagnostic('validate'))
            with files.lock('reservation', launch_id=launch_id) as probe:
                if probe != CtrlBusy('reservation'):
                    raise CtrlError('lock', diagnostic=reservation_diagnostic('lock'))
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.set_inheritable(descriptor, False)
            lock = CtrlLock('reservation', launch_id, descriptor,
                            file_identity(os.fstat(descriptor)), file_identity(os.fstat(directory)))
            lock.check(directory)
            return lock
    except OSError as error:
        raise CtrlError('lock', diagnostic=reservation_diagnostic('lock', error)) from None


def spawn(files: CtrlFiles, launch_id: str) -> subprocess.Popen[bytes]:
    intent = files.read(CtrlIntent, launch_id=launch_id)
    if intent is None:
        raise ProcessError('spawn', diagnostic=CtrlDiagnostic(
            stage='intent', operation='read', resource=DiagnosticResource(kind='intent_record'),
            detail=RecordDetail(code='record_inconsistent'), next_action='preserve_records',
        ))
    operation: DiagnosticOperation = 'stat'
    resource: ResourceKind = 'interpreter'
    try:
        if (intent.mode != 'detached' or intent.interpreter != sys.executable
                or intent.interpreter_identity != file_identity(os.stat(sys.executable))
                or intent.boot_id != process_identity(os.getpid()).boot_id):
            raise ProcessError('spawn', diagnostic=CtrlDiagnostic(
                stage='intent', operation='validate',
                resource=DiagnosticResource(kind='intent_record'),
                detail=RecordDetail(code='record_binding_mismatch'), next_action='preserve_records',
            ))
        root = Path(__file__).absolute().parents[2]
        operation, resource = 'open', 'workspace'
        with workspace_directory(root):
            environment = {name: value for name, value in os.environ.items()
                           if not name.startswith('PYTHON')}
            environment.update(PYTHONPATH=str(root), PYTHONNOUSERSITE='1',
                               PYTHONDONTWRITEBYTECODE='1')
        operation, resource = 'lock', 'reservation'
        with (files.lock('reservation', launch_id=launch_id) as reservation,
              files._directory(launch_id) as directory):
            match reservation:
                case CtrlBusy():
                    raise CtrlError('lock', diagnostic=CtrlDiagnostic(
                        stage='reservation', operation='lock',
                        resource=DiagnosticResource(kind='reservation'),
                        detail=ProcessDetail(code='process_handle_failed'),
                        os_cause='busy', next_action='wait',
                    ))
                case CtrlLock():
                    reservation.check(directory)
                case unreachable:
                    assert_never(unreachable)
            operation, resource = 'open', 'log_file'
            with private_descriptor(directory, 'output.log', create=True) as output:
                operation = 'write'
                fcntl.fcntl(output, fcntl.F_SETFL, os.O_APPEND | os.O_NONBLOCK)
                operation, resource = 'spawn', 'process'
                return subprocess.Popen(
                    [sys.executable, '-P', '-m', 'relay_engine.cli_ctrl_child',
                     '--workspace', files.workspace.path, '--launch-id', launch_id,
                     '--reservation-fd', str(reservation.descriptor)],
                    cwd=files.workspace.path, env=environment, stdin=subprocess.DEVNULL,
                    stdout=output, stderr=subprocess.STDOUT, shell=False, close_fds=True,
                    pass_fds=(reservation.descriptor,), start_new_session=True,
                )
    except OSError as error:
        raise ProcessError('spawn', diagnostic=CtrlDiagnostic(
            stage='spawn', operation=operation, resource=DiagnosticResource(kind=resource),
            detail=ProcessDetail(code='process_spawn_failed'), os_cause=normalize_os_cause(error),
            next_action='inspect_process',
        )) from None
    except RuntimeStateError:
        raise ProcessError('spawn', diagnostic=identity_unavailable('spawn')) from None
