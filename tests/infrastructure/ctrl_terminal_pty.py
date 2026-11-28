import errno
import fcntl
import json
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypedDict


class TerminalReceipt(TypedDict):
    line: str | None
    canonical: bool
    echo: bool
    event_loop: bool
    columns: int


class TerminalProcess:
    def __init__(self, process: subprocess.Popen[bytes], master: int) -> None:
        self.process = process
        self.master = master
        self.raw = bytearray()
        self.offset = 0

    def send(self, data: bytes) -> None:
        os.write(self.master, data)

    def until(self, marker: bytes) -> bytes:
        deadline = time.monotonic() + 10
        while marker not in self.raw[self.offset:]:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.master], [], [], remaining)[0]:
                raise AssertionError(f'Terminal marker {marker!r} missing: {bytes(self.raw)!r}')
            try:
                data = os.read(self.master, 65536)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                data = b''
            if not data:
                raise AssertionError(f'Terminal closed before {marker!r}: {bytes(self.raw)!r}')
            self.raw.extend(data)
        end = self.raw.index(marker, self.offset) + len(marker)
        result = bytes(self.raw[self.offset:end])
        self.offset = end
        return result

    def receipt(self) -> TerminalReceipt:
        self.until(b'RECEIPT ')
        line = self.until(b'\n').decode().strip()
        parsed: TerminalReceipt = json.loads(line)
        return parsed

    def resize(self, columns: int) -> None:
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack('HHHH', 24, columns, 0, 0))
        self.process.send_signal(signal.SIGWINCH)


@contextmanager
def terminal_process(workspace: Path, *, columns: int = 80, count: int = 1,
                     handoff: bool = False) -> Iterator[TerminalProcess]:
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, columns, 0, 0))
    arguments = [sys.executable, '-m', 'tests.infrastructure.ctrl_terminal_harness',
                 str(workspace), str(count)]
    if handoff:
        arguments.append('--handoff')
    try:
        with subprocess.Popen(
            arguments, stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
            env=os.environ | {'PYTHONPATH': os.pathsep.join((str(Path('src').absolute()),
                                                           str(Path.cwd()))),
                              'TERM': 'xterm-256color', 'PROMPT_TOOLKIT_NO_CPR': '1',
                              'PYTHONDONTWRITEBYTECODE': '1'},
        ) as process:
            child = TerminalProcess(process, master)
            try:
                yield child
            finally:
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=10)
                evidence = Path(os.environ.get('CTRL_T7A_EVIDENCE', workspace))
                evidence.mkdir(exist_ok=True)
                (evidence / f'pty-{workspace.name}-{columns}.ansi').write_bytes(child.raw)
                (evidence / f'pty-{workspace.name}-{columns}.json').write_text(json.dumps({
                    'pid': process.pid, 'returncode': process.returncode, 'reaped': True,
                    'columns': columns, 'master_closed_on_context_exit': True,
                    'slave_closed_on_context_exit': True,
                }))
    finally:
        os.close(master)
        os.close(slave)
