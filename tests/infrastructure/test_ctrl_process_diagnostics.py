import errno
import os
import pty
import signal
import subprocess
import sys
import termios
from collections.abc import Iterator
from pathlib import Path
from typing import Literal, TextIO, assert_never
from unittest.mock import patch

import pytest

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_commands import ForegroundCommand
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_foreground import operation_reservation, run_foreground
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.infrastructure.ctrl_process_fixture import prepare, running_child


class FalsyInterrupt(KeyboardInterrupt):
    def __bool__(self) -> bool:
        return False


class FalsyExit(SystemExit):
    def __bool__(self) -> bool:
        return False


@pytest.fixture
def terminal() -> Iterator[TextIO]:
    master, slave = pty.openpty()
    with os.fdopen(master, 'rb'), os.fdopen(slave, 'r') as stream:
        yield stream


def test_preserves_caller_error_when_reservation_body_raises(tmp_path: Path) -> None:
    # Given an independently held foreground reservation and an unrelated caller OS failure.
    failure = OSError(errno.EIO, 'CANARY caller')
    with open_ctrl_files(tmp_path, create=True) as files:
        # When caller execution fails inside the protected body.
        with pytest.raises(OSError) as raised, operation_reservation(files):
            raise failure
        # Then the exact caller error survives and the independent reservation is released.
        assert raised.value is failure
        with operation_reservation(files) as descriptor:
            assert os.fstat(descriptor).st_nlink == 1


def test_reports_reservation_failure_when_foreground_lock_is_denied(tmp_path: Path) -> None:
    # Given valid controller storage but an OS-denied foreground flock.
    with open_ctrl_files(tmp_path, create=True) as files:
        # When the reservation cannot be acquired.
        with (patch('fcntl.flock', side_effect=PermissionError(errno.EPERM, 'CANARY lock')),
              pytest.raises(CtrlError) as raised, operation_reservation(files)):
            pytest.fail('denied reservation admitted')
        # Then the OS cause survives without disclosing raw error text.
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None
        assert diagnostic.operation == 'lock'
        assert diagnostic.resource.kind == 'reservation'
        assert diagnostic.os_cause == 'permission_denied'
        assert 'CANARY' not in diagnostic.model_dump_json()


def test_reports_terminal_setup_when_attribute_capture_fails(
    tmp_path: Path, terminal: TextIO,
) -> None:
    # Given a real terminal whose attribute read fails at the OS boundary.
    with (patch.object(sys, 'stdin', terminal),
          patch('termios.tcgetattr', side_effect=termios.error(errno.EIO, 'CANARY terminal')),
          patch('subprocess.Popen') as spawn, pytest.raises(ProcessError) as raised):
        # When foreground setup runs; Then no child is created and the terminal read is diagnosed.
        run_foreground(tmp_path, ForegroundCommand(('config', 'check')))
    diagnostic = raised.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == 'process_handle_failed'
    assert diagnostic.stage == 'foreground'
    assert diagnostic.resource.kind == 'terminal'
    assert diagnostic.operation == 'read'
    assert diagnostic.os_cause == 'io_error'
    spawn.assert_not_called()


@pytest.mark.parametrize('primary', [KeyboardInterrupt(), FalsyInterrupt(), SystemExit(7)])
def test_preserves_primary_when_terminal_restoration_also_fails(
    tmp_path: Path, terminal: TextIO, primary: BaseException,
) -> None:
    # Given a primary interruption, including one whose truth value is false.
    previous = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    with (patch.object(sys, 'stdin', terminal),
          patch('subprocess.Popen', side_effect=primary),
          patch('termios.tcsetattr', side_effect=termios.error(errno.EIO, 'CANARY restore')),
          pytest.raises(type(primary)) as raised):
        # When terminal cleanup also fails; Then preserve the primary exception's identity.
        run_foreground(tmp_path, ForegroundCommand(('config', 'check')))
    assert raised.value is primary
    assert {number: signal.getsignal(number) for number in previous} == previous


@pytest.mark.parametrize('ambient', [False, True])
def test_reports_terminal_restore_when_child_has_successfully_exited(
    tmp_path: Path, terminal: TextIO, ambient: bool,
) -> None:
    # Given an actual provider-free child and a terminal restoration failure.
    with (subprocess.Popen([sys.executable, '-c', 'raise SystemExit(0)']) as child,
          patch.object(sys, 'stdin', terminal), patch('subprocess.Popen', return_value=child),
          patch('termios.tcsetattr', side_effect=termios.error(errno.EIO, 'CANARY restore')),
          pytest.raises(ProcessError) as raised):
        # When the child exits successfully; Then the terminal write failure remains visible.
        try:
            if ambient:
                raise LookupError('handled outside foreground ownership')
        except LookupError:
            run_foreground(tmp_path, ForegroundCommand(('config', 'check')))
        else:
            run_foreground(tmp_path, ForegroundCommand(('config', 'check')))
    diagnostic = raised.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == 'process_handle_failed'
    assert diagnostic.resource.kind == 'terminal'
    assert diagnostic.operation == 'write'


def test_reports_wait_failure_when_foreground_wait_syscall_fails(
    tmp_path: Path, terminal: TextIO,
) -> None:
    # Given a real child and a one-shot OS wait error; cleanup can still reap the child.
    original = os.waitpid
    with subprocess.Popen([sys.executable, '-c', 'raise SystemExit(0)']) as child:
        calls = 0

        def wait(pid: int, options: int) -> tuple[int, int]:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError(errno.EIO, 'CANARY wait')
            return original(pid, options)

        with (patch.object(sys, 'stdin', terminal), patch('subprocess.Popen', return_value=child),
              patch('os.waitpid', wait), pytest.raises(ProcessError) as raised):
            # When the real foreground wait fails; Then it is not mislabeled as spawning.
            run_foreground(tmp_path, ForegroundCommand(('config', 'check')))
    assert raised.value.category == 'wait'
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'process_wait_failed'
    assert raised.value.diagnostic.os_cause == 'io_error'


@pytest.mark.parametrize('operation', ['wait', 'signal'])
def test_reports_process_operation_when_live_handle_syscall_is_denied(
    tmp_path: Path, operation: Literal['wait', 'signal'],
) -> None:
    # Given an actual registered live child and an acquired pidfd capability.
    with running_child(tmp_path) as fixture, fixture.processes.open('launch-1') as handle:
        target = ('selectors.EpollSelector.select' if operation == 'wait'
                  else 'signal.pidfd_send_signal')
        # When the selected OS boundary fails; Then the operation remains distinct and safe.
        with (patch(target, side_effect=PermissionError(errno.EACCES, 'CANARY operation')),
              pytest.raises(ProcessError) as raised):
            match operation:
                case 'wait':
                    handle.wait(0)
                case 'signal':
                    handle.terminate()
                case unreachable:
                    assert_never(unreachable)
        assert raised.value.category == operation
        assert raised.value.diagnostic is not None
        assert raised.value.diagnostic.os_cause == 'permission_denied'
        assert fixture.child.wait(0) is None


def test_reports_missing_registration_when_no_child_was_registered(tmp_path: Path) -> None:
    # Given a real prepared launch with no registered child.
    with open_ctrl_files(tmp_path, create=True) as files:
        prepare(files)
        # When opening the launch; Then registration absence is distinct from identity mismatch.
        with pytest.raises(ProcessError) as raised, CtrlProcesses(files).open('launch-1'):
            pytest.fail('unregistered launch returned a handle')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'process_registration_missing'


def test_preserves_uncertainty_when_proc_identity_cannot_be_read(tmp_path: Path) -> None:
    # Given a real registered child whose proc observation is unavailable.
    with running_child(tmp_path) as fixture:
        # When proc identity reads fail; Then no guessed exit or positive mismatch is reported.
        with (patch('pathlib.Path.open', side_effect=PermissionError(errno.EACCES, 'CANARY proc')),
              pytest.raises(ProcessError) as raised,
              fixture.processes.open('launch-1')):
            pytest.fail('unreadable identity returned a handle')
        assert raised.value.diagnostic is not None
        assert raised.value.diagnostic.code == 'observation_unavailable'
        assert raised.value.diagnostic.effects.physical_exit is None
        assert fixture.child.wait(0) is None


@pytest.mark.parametrize('primary', [
    PermissionError(errno.EACCES, 'CANARY primary wait'), SystemExit(9), FalsyExit(9),
])
def test_preserves_primary_when_popen_exit_wait_also_fails(
    tmp_path: Path, terminal: TextIO, primary: OSError | SystemExit,
) -> None:
    # Given an actual child, a primary wait/interrupt failure and a distinct cleanup wait error.
    original = os.waitpid
    failures = iter((primary, OSError(errno.EIO, 'CANARY cleanup wait')))
    with subprocess.Popen([sys.executable, '-c', 'raise SystemExit(0)']) as child:
        def wait(pid: int, options: int) -> tuple[int, int]:
            failure = next(failures, None) if pid == child.pid else None
            if failure is not None:
                raise failure
            return original(pid, options)

        # When Popen cleanup also fails; Then preserve the primary diagnosis or exact interrupt.
        with (patch.object(sys, 'stdin', terminal), patch('subprocess.Popen', return_value=child),
              patch('os.waitpid', wait)):
            match primary:
                case OSError():
                    with pytest.raises(ProcessError) as raised:
                        run_foreground(tmp_path, ForegroundCommand(('config', 'check')))
                    assert raised.value.diagnostic is not None
                    assert raised.value.diagnostic.os_cause == 'permission_denied'
                case SystemExit():
                    with pytest.raises(SystemExit) as interrupted:
                        run_foreground(tmp_path, ForegroundCommand(('config', 'check')))
                    assert interrupted.value is primary
                case unreachable:
                    assert_never(unreachable)
