import fcntl
import os
import socket
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from pydantic import BaseModel, ConfigDict

from relay_engine.domain.ctrl_state import CtrlIntent
from relay_engine.domain.ctrl_values import EnvironmentCredentials
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses, OwnedChild
from relay_engine.infrastructure.ctrl_security import private_descriptor
from relay_engine.infrastructure.runtime_files import file_identity
from relay_engine.infrastructure.runtime_identity import process_identity


def prepare(files: CtrlFiles) -> None:
    with files.lock() as owner:
        assert isinstance(owner, CtrlLock)
        files.create_launch('launch-1', owner)
        files.write(CtrlIntent(
            version=1, workspace=files.workspace, launch_id='launch-1', operation_id='op-1',
            mode='detached', cwd=files.workspace.path, interpreter=sys.executable,
            interpreter_identity=file_identity(os.stat(sys.executable)),
            config_path=files.workspace.path + '/runtime/config.yaml', config_digest='a' * 64,
            database_path=files.workspace.path + '/runtime/inbox.db',
            database_parent=files.workspace.identity, database_identity=None,
            credentials=EnvironmentCredentials(), boot_id=process_identity(os.getpid()).boot_id,
            created_at_ms=1,
        ), owner)


class Receipt(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra='forbid')
    cwd: str
    sid: int
    pid: int
    stdin_eof: bool
    descriptors: tuple[str, ...]
    import_root: str
    reservation_inheritable: bool


@dataclass(frozen=True, slots=True)
class FixtureChild:
    files: CtrlFiles
    processes: CtrlProcesses
    child: OwnedChild
    channel: socket.socket
    receipt: Receipt


@contextmanager
def fixture_spawn() -> Iterator[None]:
    """Substitute only the future T3 module with a dedicated test script at the OS boundary."""
    original = subprocess.Popen

    def start(
        args: Sequence[str], *, cwd: str, env: Mapping[str, str], stdin: int,
        stdout: int, stderr: int, shell: bool, close_fds: bool,
        pass_fds: tuple[int, ...], start_new_session: bool,
    ) -> subprocess.Popen[bytes]:
        assert list(args[:4]) == [sys.executable, '-P', '-m', 'relay_engine.cli_ctrl_child']
        assert shell is False and close_fds is True and start_new_session is True
        assert stdin == subprocess.DEVNULL and stderr == subprocess.STDOUT
        assert len(pass_fds) == 1
        assert list(args[4:]) == [
            '--workspace', cwd, '--launch-id', 'launch-1', '--reservation-fd', str(pass_fds[0]),
        ]
        root = Path(__file__).absolute().parents[2] / 'src'
        assert env['PYTHONPATH'] == str(root)
        script = Path(__file__).with_name('ctrl_process_child.py').absolute()
        return original(
            [*args[:2], str(script), *args[4:]],
            cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr,
            shell=shell, close_fds=close_fds, pass_fds=pass_fds,
            start_new_session=start_new_session,
        )

    with patch('relay_engine.infrastructure.ctrl_spawn.subprocess.Popen', start):
        yield


@contextmanager
def running_child(workspace: Path) -> Iterator[FixtureChild]:
    before = set(Path('/proc/self/fd').iterdir())
    with open_ctrl_files(workspace, create=True) as files:
        prepare(files)
        directory = workspace / 'runtime/notify_bot_ctrl/launches/launch-1'
        with socket.socket(socket.AF_UNIX) as listener:
            listener.settimeout(10)
            # Linux AF_UNIX paths are limited to 108 bytes; use the pinned directory FD path.
            with files._directory('launch-1') as fd:
                listener.bind(f'/proc/self/fd/{fd}/fixture.sock')
            listener.listen(1)
            processes = CtrlProcesses(files)
            with (fixture_spawn(), files.lock() as controller,
                  files.lock('history') as history, files._directory('launch-1') as launch,
                  private_descriptor(launch, 'owner.lock', create=True) as engine):
                assert isinstance(controller, CtrlLock) and isinstance(history, CtrlLock)
                fcntl.flock(engine, fcntl.LOCK_EX | fcntl.LOCK_NB)
                for descriptor in (controller.descriptor, history.descriptor, engine):
                    os.set_inheritable(descriptor, True)
                child = processes.spawn('launch-1')
            connection: socket.socket | None = None
            try:
                connection, _ = listener.accept()
                connection.settimeout(10)
                raw = bytearray()
                while not raw.endswith(b'\n'):
                    part = connection.recv(1)
                    assert part, (directory / 'output.log').read_text()
                    raw.extend(part)
                receipt = Receipt.model_validate_json(raw)
                yield FixtureChild(files, processes, child, connection, receipt)
            finally:
                if connection is not None:
                    try:
                        connection.sendall(b'X')
                    except BrokenPipeError:
                        assert child.wait(10) is not None
                    connection.close()
                assert child.wait(20) is not None
    assert set(Path('/proc/self/fd').iterdir()) == before
