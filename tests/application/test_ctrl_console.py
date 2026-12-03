import subprocess
import sys
from pathlib import Path

import pytest

from relay_engine.domain.ctrl_commands import find_command
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from tests.application.ctrl_console_fixture import environment, invoke


@pytest.mark.parametrize('words', [('history',), ('history', 'clear'), ('logs',),
                                   ('exit',), ('quit',), ('exit', '--stop')])
def test_runs_console_action_when_invoked_once_without_tty(
    tmp_path: Path, words: tuple[str, ...],
) -> None:
    # Given no engine or selected configuration.
    with open_ctrl_files(tmp_path, create=True):
        pass
    # When a real one-shot console action runs; Then it succeeds without opening a REPL/DB.
    result = invoke(tmp_path, *words)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / 'runtime/inbox.db').exists()


@pytest.mark.parametrize('words', [('logs', '--lines', '0'), ('logs', '--lines', '1001'),
                                   ('exit', '--wait-seconds', '1'),
                                   ('quit', '--stop', '--wait-seconds', 'nan'),
                                   ('exit', '--stop', '--wait-seconds', '0')])
def test_rejects_action_when_local_constraints_are_invalid(
    tmp_path: Path, words: tuple[str, ...],
) -> None:
    # Given invalid action limits or an exit observation budget without --stop.
    # When parsed by the real CLI; Then usage remains 2 with safe output.
    result = invoke(tmp_path, *words)
    assert result.returncode == 2
    assert 'Traceback' not in result.stdout + result.stderr


def test_resolves_nested_command_when_parent_precedes_child() -> None:
    # Given both history and history clear in one immutable catalog.
    # When resolving the longer path; Then the child wins independently of tuple order.
    command = find_command(('history', 'clear'))
    assert command is not None and command.path == ('history', 'clear')


def test_keeps_non_tty_bare_invocation_cold_when_no_command_is_supplied(tmp_path: Path) -> None:
    # Given an uninitialized workspace and captured non-terminal streams.
    # When opening the actual entrypoint without a command; Then no state is created.
    result = invoke(tmp_path)
    assert result.returncode == 2
    assert not (tmp_path / 'runtime').exists()


def test_clears_durable_history_when_longer_one_shot_command_is_used(tmp_path: Path) -> None:
    # Given a private history with an admitted command.
    from relay_engine.infrastructure.ctrl_history import CtrlHistory

    with open_ctrl_files(tmp_path, create=True) as files:
        CtrlHistory(files).append('status')
    # When the actual nested command runs; Then the owned history is empty on reopen.
    result = invoke(tmp_path, 'history', 'clear')
    assert result.returncode == 0, result.stderr
    with open_ctrl_files(tmp_path) as files:
        assert CtrlHistory(files).read() == ()
    assert 'status' not in result.stdout


@pytest.mark.parametrize('words', [('help',), ('help', 'history'), ('history', 'clear', '--help'),
                                   ('help', 'logs'), ('quit', '--help')])
def test_routes_console_help_when_no_runtime_storage_exists(
    tmp_path: Path, words: tuple[str, ...],
) -> None:
    # Given no controller storage.
    # When help routes a real catalog command; Then it is cold and returns success.
    result = invoke(tmp_path, *words)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / 'runtime').exists()


def test_preserves_one_shot_status_when_previous_repl_failures_do_not_exist(tmp_path: Path) -> None:
    # Given controller storage without an engine database.
    # When the existing cold status command fails; Then its original status 1 is preserved.
    result = invoke(tmp_path, 'status', '-c', 'missing.yaml')
    legacy = subprocess.run((sys.executable, '-m', 'relay_engine', 'status', '-c', 'missing.yaml'),
                            env=environment(), capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert (result.stdout, result.stderr) == (legacy.stdout, legacy.stderr)
