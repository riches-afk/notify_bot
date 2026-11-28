import fcntl
import os
import signal
import subprocess
import sys
import termios
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import assert_never

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_commands import ForegroundCommand
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_security import private_descriptor


@contextmanager
def operation_reservation(files: CtrlFiles) -> Iterator[int]:
    """Retain a stable independent lock through child exit, including interpreter finalizers."""
    try:
        with (files._directory() as directory,
              private_descriptor(directory, 'foreground.lock', create=True) as descriptor):
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CtrlError('lock') from None
            os.fsync(directory)
            yield descriptor
    except OSError:
        raise CtrlError('lock') from None


def run_foreground(
    workspace: Path, command: ForegroundCommand, reservation: int | None = None,
) -> int:
    match command.mode:
        case 'legacy':
            module = 'relay_engine'
        case 'onboarding':
            module = 'relay_engine.application.ctrl_onboarding'
        case unreachable:
            assert_never(unreachable)
    environment = {key: value for key, value in os.environ.items() if not key.startswith('PYTHON')}
    environment.update(PYTHONPATH=str(Path(__file__).absolute().parents[2]),
                       PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
    previous = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    child: subprocess.Popen[bytes] | None = None
    pending: list[int] = []
    terminal = sys.stdin.fileno() if sys.stdin.isatty() else None
    attributes = None if terminal is None else termios.tcgetattr(terminal)

    def interrupt(signum: int, frame: FrameType | None) -> None:
        if child is None:
            pending.append(signum)
        elif child.poll() is None:
            child.send_signal(signum)

    try:
        for signum in previous:
            signal.signal(signum, interrupt)
        with subprocess.Popen(
            (sys.executable, '-P', '-m', module, *command.argv), cwd=workspace, env=environment,
            shell=False, close_fds=True, pass_fds=() if reservation is None else (reservation,),
        ) as process:
            child = process
            for pending_signal in pending:
                interrupt(pending_signal, None)
            code = process.wait()
        return code if code >= 0 else 128 - code
    except OSError:
        raise ProcessError('spawn') from None
    finally:
        try:
            if terminal is not None and attributes is not None:
                termios.tcsetattr(terminal, termios.TCSADRAIN, attributes)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
