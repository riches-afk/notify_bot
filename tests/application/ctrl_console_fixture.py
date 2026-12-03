import errno
import fcntl
import json
import os
import pty
import signal
import struct
import subprocess
import sys
import termios
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from uuid import uuid4

import anyio

from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from tests.infrastructure.ctrl_terminal_pty import TerminalProcess

ROOT = Path(__file__).resolve().parents[2]


def environment() -> dict[str, str]:
    return os.environ | {'PYTHONPATH': os.pathsep.join((str(ROOT / 'src'), str(ROOT))),
                         'PYTHONDONTWRITEBYTECODE': '1', 'TERM': 'xterm-256color',
                         'PROMPT_TOOLKIT_NO_CPR': '1'}


@dataclass(frozen=True, slots=True)
class ConsoleLaunch:
    workspace: Path
    arguments: tuple[str, ...] = ()
    columns: int = 80
    environment: Mapping[str, str] = field(default_factory=environment)
    entry: tuple[str, ...] = ('-m', 'relay_engine.cli_ctrl')


class ConsoleProcess(TerminalProcess):
    def prompt(self) -> bytes:
        return self.until(b'notify>')

    def command(self, line: str, expected: bytes) -> bytes:
        self.send(line.encode() + b'\r')
        return self.until(expected) + self.prompt()

    def finish(self, line: bytes = b'exit\r') -> int:
        self.send(line)
        return self.process.wait(timeout=20)


@contextmanager
def console_process(launch: ConsoleLaunch) -> Iterator[ConsoleProcess]:
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, launch.columns, 0, 0))
    try:
        with subprocess.Popen(
            (sys.executable, *launch.entry, '--workspace', str(launch.workspace),
             *launch.arguments),
            cwd=ROOT, stdin=slave, stdout=slave, stderr=slave,
            env=launch.environment, start_new_session=True,
        ) as process:
            os.close(slave)
            slave = -1
            child = ConsoleProcess(process, master)
            try:
                yield child
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    child.send(b'\x15exit\r')
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        process.wait(timeout=20)
                while True:
                    try:
                        data = os.read(master, 65536)
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        break
                    if not data:
                        break
                    child.raw.extend(data)
                attributes = termios.tcgetattr(master)
                evidence = Path(os.environ.get('CTRL_T7B_EVIDENCE', launch.workspace))
                name = f'console-{launch.workspace.name}-{launch.columns}-{uuid4().hex[:6]}'
                (evidence / (name + '.ansi')).write_bytes(child.raw)
                (evidence / (name + '.json')).write_text(json.dumps({
                    'pid': process.pid, 'returncode': process.returncode, 'reaped': True,
                    'columns': launch.columns, 'canonical': bool(attributes[3] & termios.ICANON),
                    'echo': bool(attributes[3] & termios.ECHO), 'pty_closed_on_context_exit': True,
                }))
    finally:
        os.close(master)
        if slave >= 0:
            os.close(slave)


def invoke(workspace: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        (sys.executable, '-m', 'relay_engine.cli_ctrl', '--workspace', str(workspace), *arguments),
        cwd=ROOT, env=environment(), capture_output=True, text=True, check=False, timeout=25,
    )


@contextmanager
def established_console_process(launch: ConsoleLaunch) -> Iterator[ConsoleProcess]:
    with open_ctrl_files(launch.workspace, create=True):
        pass
    with console_process(launch) as child:
        yield child


@contextmanager
def managed_workspace(workspace: Path) -> Iterator[Path]:
    (workspace / 'runtime').mkdir(mode=0o700)
    config = workspace / 'runtime/config.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/inbox.db}\n')
    try:
        yield config
    finally:
        if (workspace / 'runtime/notify_bot_ctrl').exists():
            with open_ctrl_files(workspace) as files:
                result = anyio.run(partial(ManagedStop(files).stop, wait_seconds=15))
                assert result.stopped
