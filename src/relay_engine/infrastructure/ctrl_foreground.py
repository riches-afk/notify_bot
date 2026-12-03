import fcntl
import os
import signal
import subprocess
import sys
import termios
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import FrameType
from typing import Literal, assert_never

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_commands import ForegroundCommand
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    ProcessDetail,
    normalize_os_cause,
)
from relay_engine.domain.ctrl_diagnostics_codes import (
    DiagnosticOperation,
    ProcessCode,
    ResourceKind,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_process_diagnostics import reservation_diagnostic
from relay_engine.infrastructure.ctrl_security import private_descriptor


@contextmanager
def operation_reservation(files: CtrlFiles) -> Iterator[int]:
    """Retain a stable independent lock through child exit, including interpreter finalizers."""
    with ExitStack() as stack:
        operation: DiagnosticOperation = 'open'
        try:
            directory = stack.enter_context(files._directory())
            descriptor = stack.enter_context(
                private_descriptor(directory, 'foreground.lock', create=True))
            operation = 'lock'
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            operation = 'fsync'
            os.fsync(directory)
        except OSError as error:
            raise CtrlError('lock', diagnostic=reservation_diagnostic(operation, error)) from None
        yield descriptor


def _foreground_error(
    category: Literal['handle', 'spawn', 'wait', 'signal'],
    operation: DiagnosticOperation, error: OSError | termios.error,
) -> ProcessError:
    code: ProcessCode
    resource: ResourceKind = 'process'
    match category:
        case 'handle':
            code, resource = 'process_handle_failed', 'terminal'
        case 'spawn':
            code = 'process_spawn_failed'
        case 'wait':
            code = 'process_wait_failed'
        case 'signal':
            code = 'process_signal_failed'
        case unreachable:
            assert_never(unreachable)
    match error:
        case OSError():
            cause = normalize_os_cause(error)
        case termios.error():
            cause = normalize_os_cause(OSError(error.args[0], ''))
        case unreachable_error:
            assert_never(unreachable_error)
    return ProcessError(category, diagnostic=CtrlDiagnostic(
        stage='foreground', operation=operation, resource=DiagnosticResource(kind=resource),
        detail=ProcessDetail(code=code), os_cause=cause,
    ))


def run_foreground(
    workspace: Path, command: ForegroundCommand, reservation: int | None = None,
) -> int:
    environment = {key: value for key, value in os.environ.items() if not key.startswith('PYTHON')}
    environment.update(PYTHONPATH=str(Path(__file__).absolute().parents[2]),
                       PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
    previous = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    child: subprocess.Popen[bytes] | None = None
    pending: list[int] = []
    try:
        terminal = sys.stdin.fileno() if sys.stdin.isatty() else None
        attributes = None if terminal is None else termios.tcgetattr(terminal)
    except (OSError, termios.error) as error:
        raise _foreground_error('handle', 'read', error) from None

    def interrupt(signum: int, frame: FrameType | None) -> None:
        if child is None:
            pending.append(signum)
        else:
            try:
                live = child.poll() is None
            except OSError as error:
                raise _foreground_error('wait', 'wait', error) from None
            if live:
                try:
                    child.send_signal(signum)
                except OSError as error:
                    raise _foreground_error('signal', 'signal', error) from None

    completed = False
    try:
        for signum in previous:
            try:
                signal.signal(signum, interrupt)
            except OSError as error:
                raise _foreground_error('signal', 'attach', error) from None
        try:
            process = subprocess.Popen(
                (sys.executable, '-P', '-m', 'relay_engine', *command.argv),
                cwd=workspace, env=environment,
                shell=False, close_fds=True, pass_fds=() if reservation is None else (reservation,),
            )
        except OSError as error:
            raise _foreground_error('spawn', 'spawn', error) from None
        process.__enter__()
        child_completed = False
        try:
            child = process
            for pending_signal in pending:
                interrupt(pending_signal, None)
            try:
                code = process.wait()
            except OSError as error:
                raise _foreground_error('wait', 'wait', error) from None
            child_completed = True
        finally:
            primary = None if child_completed else sys.exception()
            try:
                process.__exit__(*sys.exc_info())
            except OSError as error:
                if primary is None:
                    raise _foreground_error('wait', 'wait', error) from None
        completed = True
        return code if code >= 0 else 128 - code
    finally:
        primary = None if completed else sys.exception()
        cleanup: ProcessError | None = None
        if terminal is not None and attributes is not None:
            try:
                termios.tcsetattr(terminal, termios.TCSADRAIN, attributes)
            except (OSError, termios.error) as error:
                cleanup = _foreground_error('handle', 'write', error)
        for signum, handler in previous.items():
            try:
                signal.signal(signum, handler)
            except OSError as error:
                if cleanup is None:
                    cleanup = _foreground_error('signal', 'signal', error)
        if primary is None and cleanup is not None:
            raise cleanup from None
