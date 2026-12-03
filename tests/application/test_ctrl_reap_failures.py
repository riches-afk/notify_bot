import errno
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain, repeat
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_command_reports import command_failure
from relay_engine.application.ctrl_commands import CommandParsers, ControllerCommands
from relay_engine.application.ctrl_entrypoint import invoke_controller
from relay_engine.cli_ctrl import _legacy, main
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_commands import find_command
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses, OwnedChild
from tests.application.ctrl_start_fixture import minimal_config

type Reportable = (
    ValueConstraintError | ConfigurationError | StorageError | ProcessError | CtrlError
)
type Surface = Literal['command', 'cli', 'repl']


class SentinelError(LookupError):
    def __bool__(self) -> bool:
        return False


class FalsyStorageError(StorageError):
    def __bool__(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class ReapingOwner:
    commands: ControllerCommands
    child: subprocess.Popen[bytes]
    reported: list[Reportable]

    def invoke(self, surface: Surface) -> int:
        words = ('db', 'backup', '-c', 'runtime/config.yaml', '--output', 'runtime/backup.db')
        match surface:
            case 'command':
                command = find_command(words)
                assert command is not None
                return self.commands.execute(command, words)
            case 'cli':
                return main(('--workspace', self.commands.files.workspace.path, *words))
            case 'repl':
                with (patch.object(sys.stdin, 'isatty', return_value=True),
                      patch.object(sys.stdout, 'isatty', return_value=True)):
                    return main(('--workspace', self.commands.files.workspace.path))
            case unreachable:
                assert_never(unreachable)


@pytest.fixture
def owner(tmp_path: Path) -> Iterator[ReapingOwner]:
    with (open_ctrl_files(tmp_path, create=True) as files,
          subprocess.Popen((sys.executable, '-c', 'raise SystemExit(0)')) as child):
        child.wait(timeout=5)
        minimal_config(tmp_path)
        commands = ControllerCommands(files, CommandParsers(_legacy))
        processes = CtrlProcesses(files)
        processes._children['owned'] = OwnedChild(child)
        commands._processes = processes
        reported: list[Reportable] = []

        def report(error: Reportable) -> int:
            reported.append(error)
            return command_failure(error)

        master, slave = os.openpty()
        with (os.fdopen(master, 'rb'), os.fdopen(slave, 'r') as terminal,
              patch.object(sys, 'stdin', terminal),
              patch('relay_engine.application.ctrl_entrypoint.ControllerCommands',
                    return_value=commands),
              patch('relay_engine.infrastructure.ctrl_foreground.subprocess.Popen',
                    return_value=child),
              patch('relay_engine.infrastructure.ctrl_terminal.CtrlTerminal.read_command',
                    side_effect=('db backup -c runtime/config.yaml --output runtime/backup.db',
                                 EOFError())),
              patch.object(sys.stdin, 'isatty', return_value=True),
              patch.object(sys.stdout, 'isatty', return_value=True),
              patch('relay_engine.cli_ctrl.command_failure', report),
              patch('relay_engine.application.ctrl_entrypoint.command_failure', report),
              patch('relay_engine.application.ctrl_console.command_failure', report)):
            yield ReapingOwner(commands, child, reported)


@pytest.fixture(params=[False, True], ids=['ordinary', 'falsy'])
def falsy(request: pytest.FixtureRequest) -> bool:
    return bool(request.param)


@pytest.fixture(params=[
    ValueConstraintError('CANARY primary'), ConfigurationError('yaml', 'CANARY primary'),
    StorageError('corrupt'), ProcessError('signal'), CtrlError('binding'),
])
def primary(
    request: pytest.FixtureRequest, falsy: bool, monkeypatch: pytest.MonkeyPatch,
) -> Reportable:
    error: Reportable = request.param
    if falsy:
        monkeypatch.setattr(type(error), '__bool__', lambda self: False, raising=False)
    return error


def test_preserves_exact_primary_when_command_reaping_also_fails(
    owner: ReapingOwner, primary: Reportable,
) -> None:
    # Given a foreground child failure and a distinct OS poll failure during owned reaping.
    with (patch.object(owner.child, 'wait', side_effect=primary),
          patch.object(owner.child, 'poll', side_effect=OSError(errno.EIO, 'CANARY reap')) as poll,
          pytest.raises(type(primary)) as raised):
        # When the real command unwinds; Then keep the primary identity and still attempt reaping.
        owner.invoke('command')
    assert raised.value is primary
    assert poll.call_count == 1


def test_reports_original_primary_when_both_command_and_cli_reaping_fail(
    owner: ReapingOwner, primary: Reportable, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given distinct poll failures at the command and outer entrypoint boundaries.
    with (patch.object(owner.child, 'wait', side_effect=primary),
          patch.object(owner.child, 'poll', side_effect=(
              OSError(errno.EIO, 'CANARY inner reap'),
              PermissionError(errno.EACCES, 'CANARY outer reap'),
          )) as poll):
        # When the actual CLI handles the nested failure.
        status = owner.invoke('cli')
    # Then its existing safe handler receives exactly the first exception, even if it is falsy.
    output = capsys.readouterr()
    assert status == 1 and owner.reported == [primary]
    assert owner.reported[0] is primary
    assert poll.call_count == 2
    assert json.loads(output.err)['result'] == 'failed'
    assert 'CANARY' not in output.err and 'Traceback' not in output.err


@pytest.mark.parametrize('primary', [SentinelError('CANARY sentinel'), StorageError('corrupt'),
                                   FalsyStorageError('corrupt')])
def test_preserves_exact_primary_when_command_repl_and_entrypoint_reaping_fail(
    owner: ReapingOwner, primary: SentinelError | StorageError,
) -> None:
    # Given an unhandled command failure crossing all three active reaping boundaries.
    with (patch.object(owner.child, 'wait', side_effect=primary),
          patch.object(owner.child, 'poll', side_effect=(
              OSError(errno.EIO, 'CANARY command reap'),
              PermissionError(errno.EACCES, 'CANARY repl reap'),
              OSError(errno.EROFS, 'CANARY entrypoint reap'),
          )) as poll, pytest.raises(type(primary)) as raised):
        # When the real interactive entrypoint unwinds through its REPL and outer owner.
        invoke_controller(('--workspace', owner.commands.files.workspace.path),
                          owner.commands.parsers)
    # Then no inner or outer cleanup replaces the exact first error or skips its reaping.
    assert raised.value is primary
    assert poll.call_count == 3
    assert owner.commands.confirmation is None


@pytest.mark.parametrize('case', [('command', 0), ('cli', 1), ('repl', 1), ('repl', 2)])
@pytest.mark.parametrize('ambient', [False, True], ids=['normal', 'handled-ambient'])
def test_reports_cleanup_failure_when_scope_completes_without_owned_primary(
    owner: ReapingOwner, case: tuple[Surface, int], ambient: bool,
) -> None:
    # Given a successful command and a poll fault only at the selected outer reaping boundary.
    surface, successful_reaps = case
    failure = OSError(errno.EIO, 'CANARY cleanup only')

    def invoke() -> ProcessError:
        match surface:
            case 'command':
                with pytest.raises(ProcessError) as raised:
                    owner.invoke(surface)
                return raised.value
            case 'cli' | 'repl':
                assert owner.invoke(surface) == 1
                assert len(owner.reported) == 1
                error = owner.reported[0]
                assert isinstance(error, ProcessError)
                return error
            case unreachable:
                assert_never(unreachable)

    with patch.object(owner.child, 'poll', side_effect=chain(
        [None] * successful_reaps, [failure], repeat(None),
    )):
        # When invoked normally or from an unrelated exception handler, without a scope failure.
        if ambient:
            try:
                raise SentinelError('CANARY ambient')
            except SentinelError:
                error = invoke()
        else:
            error = invoke()
    # Then cleanup remains observable using its unchanged typed diagnosis and safe output.
    assert isinstance(error, ProcessError) and error.category == 'wait'
    assert error.diagnostic is not None
    assert error.diagnostic.code == 'process_wait_failed'
    assert error.diagnostic.os_cause == 'io_error'


@pytest.mark.parametrize('successful_reaps', [0, 1, 2])
def test_propagates_unexpected_cleanup_when_only_an_ambient_exception_is_handled(
    owner: ReapingOwner, successful_reaps: int,
) -> None:
    # Given a successful command and an unexpected cleanup fault at each nested owner.
    cleanup = SentinelError('CANARY unexpected reap')
    with (patch.object(owner.child, 'poll', side_effect=chain(
        [None] * successful_reaps, [cleanup], repeat(None),
    )), pytest.raises(SentinelError) as raised):
        # When the real REPL is invoked from an unrelated handled exception.
        try:
            raise SentinelError('CANARY ambient')
        except SentinelError:
            invoke_controller(('--workspace', owner.commands.files.workspace.path),
                              owner.commands.parsers)
    # Then the cleanup fault escapes intact rather than being suppressed by ambient state.
    assert raised.value is cleanup
