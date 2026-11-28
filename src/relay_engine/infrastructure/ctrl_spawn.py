import fcntl
import os
import subprocess
import sys
from pathlib import Path
from typing import assert_never

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_state import CtrlIntent
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_security import private_descriptor, workspace_directory
from relay_engine.infrastructure.runtime_files import file_identity
from relay_engine.infrastructure.runtime_identity import process_identity


def inherited_reservation(files: CtrlFiles, launch_id: str, descriptor: int) -> CtrlLock:
    """Validate a passed lock capability; its owner must retain it until OS process exit."""
    try:
        with files._directory(launch_id) as directory:
            with private_descriptor(directory, 'reservation.lock') as current:
                if not os.path.samestat(os.fstat(current), os.fstat(descriptor)):
                    raise CtrlError('binding')
            with files.lock('reservation', launch_id=launch_id) as probe:
                if probe != CtrlBusy('reservation'):
                    raise CtrlError('lock')
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.set_inheritable(descriptor, False)
            lock = CtrlLock('reservation', launch_id, descriptor,
                            file_identity(os.fstat(descriptor)), file_identity(os.fstat(directory)))
            lock.check(directory)
            return lock
    except OSError:
        raise CtrlError('lock') from None


def spawn(files: CtrlFiles, launch_id: str) -> subprocess.Popen[bytes]:
    intent = files.read(CtrlIntent, launch_id=launch_id)
    if intent is None:
        raise ProcessError('spawn')
    try:
        if (intent.mode != 'detached' or intent.interpreter != sys.executable
                or intent.interpreter_identity != file_identity(os.stat(sys.executable))
                or intent.boot_id != process_identity(os.getpid()).boot_id):
            raise ProcessError('spawn')
        root = Path(__file__).absolute().parents[2]
        with workspace_directory(root):
            environment = {name: value for name, value in os.environ.items()
                           if not name.startswith('PYTHON')}
            environment.update(PYTHONPATH=str(root), PYTHONNOUSERSITE='1',
                               PYTHONDONTWRITEBYTECODE='1')
        with (files.lock('reservation', launch_id=launch_id) as reservation,
              files._directory(launch_id) as directory):
            match reservation:
                case CtrlBusy():
                    raise CtrlError('lock')
                case CtrlLock():
                    reservation.check(directory)
                case unreachable:
                    assert_never(unreachable)
            with private_descriptor(directory, 'output.log', create=True) as output:
                fcntl.fcntl(output, fcntl.F_SETFL, os.O_APPEND | os.O_NONBLOCK)
                return subprocess.Popen(
                    [sys.executable, '-P', '-m', 'relay_engine.cli_ctrl_child',
                     '--workspace', files.workspace.path, '--launch-id', launch_id,
                     '--reservation-fd', str(reservation.descriptor)],
                    cwd=files.workspace.path, env=environment, stdin=subprocess.DEVNULL,
                    stdout=output, stderr=subprocess.STDOUT, shell=False, close_fds=True,
                    pass_fds=(reservation.descriptor,), start_new_session=True,
                )
    except OSError:
        raise ProcessError('spawn') from None
