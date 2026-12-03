import ctypes
import json
import os
import pty
import select
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO, assert_never

from pydantic import TypeAdapter

from relay_engine.application.ctrl_command_reports import ProcessReport
from relay_engine.domain.ctrl_diagnostics import DiagnosticDetail
from relay_engine.domain.ctrl_diagnostics_codes import diagnostic_summary
from relay_engine.domain.ctrl_state import CtrlChild, CtrlState
from relay_engine.domain.models import JsonValue
from relay_engine.domain.runtime_status import ProcessIdentity
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.runtime_identity import process_identity
from tests.application.ctrl_console_fixture import ROOT, ConsoleProcess, environment


@dataclass(frozen=True, slots=True)
class ProcessFacts:
    pid: int
    parent: int
    group: int
    session: int
    tty: int
    foreground_group: int
    stdin: str
    stdout: str
    stderr: str
    identity: ProcessIdentity


def process_facts(pid: int) -> ProcessFacts:
    raw = Path(f'/proc/{pid}/stat').read_bytes()
    fields = raw[raw.rindex(b')') + 2:].split()
    return ProcessFacts(
        pid, int(fields[1]), int(fields[2]), int(fields[3]), int(fields[4]), int(fields[5]),
        os.readlink(f'/proc/{pid}/fd/0'), os.readlink(f'/proc/{pid}/fd/1'),
        os.readlink(f'/proc/{pid}/fd/2'), process_identity(pid),
    )


def fd_snapshot() -> tuple[tuple[int, str], ...]:
    descriptors = []
    for name in os.listdir('/proc/self/fd'):
        try:
            target = os.readlink(f'/proc/self/fd/{name}')
        except FileNotFoundError:
            continue  # The directory iterator's own descriptor has already closed.
        descriptors.append((int(name), target))
    return tuple(sorted(descriptors))


def subreaper_state() -> int:
    state = ctypes.c_int()
    if ctypes.CDLL(None, use_errno=True).prctl(37, ctypes.byref(state), 0, 0, 0) != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))
    return state.value


@contextmanager
def subreaper(workspace: Path) -> Iterator[None]:
    """Temporarily own orphan wait statuses without changing controller reports."""
    prior = subreaper_state()
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    if prctl(36, 1, 0, 0, 0) != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))
    try:
        yield
    finally:
        if prctl(36, prior, 0, 0, 0) != 0:
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number))
        restored = subreaper_state()
        (workspace / 'subreaper.json').write_text(json.dumps({
            'prior': prior, 'restored': restored,
        }))
        assert restored == prior


@dataclass(frozen=True, slots=True)
class HangupConsole:
    terminal: ConsoleProcess
    master: BinaryIO
    slave: BinaryIO
    pidfd: int

    def disconnect(self) -> None:
        self.master.close()

    def exited(self) -> int:
        assert select.select([self.pidfd], [], [], 20)[0], 'controller did not physically exit'
        return self.terminal.process.wait(timeout=0)


@contextmanager
def hangup_console(workspace: Path) -> Iterator[HangupConsole]:
    """Own the sole master; the launcher acquires the slave as its controlling TTY."""
    with ExitStack() as stack:
        master, slave = pty.openpty()
        master_stream = stack.enter_context(os.fdopen(master, 'r+b', buffering=0))
        slave_stream = stack.enter_context(os.fdopen(slave, 'r+b', buffering=0))
        env = environment() | {'TMPDIR': str(workspace / 'tmp')}
        process = stack.enter_context(subprocess.Popen(
            (sys.executable, '-m', 'tests.application.ctrl_hangup_launcher',
             '--workspace', str(workspace), '-c', 'runtime/config.yaml'),
            cwd=ROOT, stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True,
        ))
        descriptor = os.pidfd_open(process.pid, 0)
        stack.callback(os.close, descriptor)
        child = HangupConsole(ConsoleProcess(process, master), master_stream,
                              slave_stream, descriptor)
        try:
            yield child
        finally:
            child.disconnect()
            cleanup_signal = False
            if process.poll() is None and not select.select([descriptor], [], [], 2)[0]:
                signal.pidfd_send_signal(descriptor, signal.SIGTERM, None, 0)
                cleanup_signal = True
            code = child.exited()
            (workspace / 'terminal.ansi').write_bytes(child.terminal.raw)
            (workspace / 'terminal.json').write_text(json.dumps({
                'controller_pid': process.pid, 'actual_returncode': code,
                'controller_reaped': True, 'master_closed': master_stream.closed,
                'cleanup_sigterm': cleanup_signal,
            }, indent=2))
            _reap_managed(workspace)


def invoke(workspace: Path, *arguments: str) -> ProcessReport:
    result = subprocess.run(
        (sys.executable, '-m', 'relay_engine.cli_ctrl', '--workspace', str(workspace),
         *arguments), cwd=ROOT, env=environment() | {'TMPDIR': str(workspace / 'tmp')},
        capture_output=True, text=True, check=False, timeout=30,
    )
    name = arguments[0]
    (workspace / f'{name}.json').write_text(json.dumps({
        'stdout': result.stdout, 'stderr': result.stderr, 'returncode': result.returncode,
    }, indent=2))
    assert result.returncode == 0, result.stderr or result.stdout
    report = TypeAdapter(dict[str, JsonValue]).validate_json(result.stdout, strict=True)
    match report.get('diagnostic'):
        case dict() as diagnostic:
            detail = TypeAdapter(DiagnosticDetail).validate_json(
                json.dumps(diagnostic['detail']), strict=True,
            )
            assert diagnostic['code'] == detail.code
            assert diagnostic['summary'] == diagnostic_summary(detail.code)
            del diagnostic['code'], diagnostic['summary']
        case str() | int() | float() | bool() | list() | None:
            pass
        case unreachable:
            assert_never(unreachable)
    return TypeAdapter(ProcessReport).validate_json(json.dumps(report), strict=True)


def record_facts(workspace: Path, name: str, facts: ProcessFacts) -> None:
    (workspace / f'{name}.json').write_text(json.dumps(asdict(facts), indent=2))


def _reap_managed(workspace: Path) -> None:
    if not (workspace / 'runtime/notify_bot_ctrl').exists():
        return
    with open_ctrl_files(workspace) as files:
        state = files.read(CtrlState)
        if state is None:
            return
        registration = files.read(CtrlChild, launch_id=state.launch_id)
        if registration is None:
            invoke(workspace, 'stop', '--wait-seconds', '20')
            registration = files.read(CtrlChild, launch_id=state.launch_id)
        assert registration is not None, 'started child never registered for owned cleanup'
        descriptor = os.pidfd_open(registration.identity.pid, 0)
        try:
            if not select.select([descriptor], [], [], 0)[0]:
                invoke(workspace, 'stop', '--wait-seconds', '20')
            assert select.select([descriptor], [], [], 20)[0], 'managed child did not exit'
            pid, status = os.waitpid(registration.identity.pid, 0)
        finally:
            os.close(descriptor)
        (workspace / 'managed-wait.json').write_text(json.dumps({
            'reaped_pid': pid, 'wait_status': status,
            'actual_exit_code': os.waitstatus_to_exitcode(status),
            'controller_report_exit_code': 'unknown',
        }, indent=2))
        assert pid == registration.identity.pid
        assert os.waitstatus_to_exitcode(status) == 0
