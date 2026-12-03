from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_commands import CommandParsers, ControllerCommands
from relay_engine.application.ctrl_forwarding import SessionSelection
from relay_engine.application.ctrl_syntax import CommandUsageError, local_arguments
from relay_engine.domain.ctrl_commands import ForegroundCommand, find_command
from relay_engine.domain.ctrl_state import CtrlSettings, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from tests.application.ctrl_start_fixture import prepared_launch


@pytest.mark.parametrize('words', [
    ('matrix', 'login'),
    ('matrix', 'login', '--target-id', 'room', '--trust-mode', 'tofu'),
    ('matrix', 'resume', '--client-id', '14653128907430852617'),
    ('matrix', 'resume', '--client-id', '14653128907430852617', '--trust-mode', 'sas'),
    ('matrix', 'lsid'),
    ('matrix', 'deleteid', '14653128907430852617'),
])
def test_forwards_main_cli_contract_when_managed_identity_command_runs(
    tmp_path: Path, words: tuple[str, ...],
) -> None:
    # Given valid selected YAML, private local storage and one main CLI validator.
    config = tmp_path / 'relay.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/inbox.db}\n'
                      'matrix: {base_path: runtime/matrix}\n', encoding='utf-8')
    validated: list[tuple[str, ...]] = []
    invocations: list[ForegroundCommand] = []

    def validate(argv: Sequence[str]) -> None:
        validated.append(tuple(argv))

    def foreground(workspace: Path, invocation: ForegroundCommand,
                   reservation: int | None = None) -> int:
        invocations.append(invocation)
        assert workspace == tmp_path
        assert (reservation is not None) == (words[:2] != ('matrix', 'lsid'))
        return 7

    with open_ctrl_files(tmp_path, create=True) as files:
        (tmp_path / 'runtime/matrix').mkdir(mode=0o700)
        commands = ControllerCommands(files, CommandParsers(validate), SessionSelection(config))
        commands.confirmation = lambda command, argv: pytest.fail('controller confirmation')
        command = find_command(words)
        assert command is not None
        # When the controller crosses its foreground process boundary.
        with patch('relay_engine.application.ctrl_commands.run_foreground', foreground):
            result = commands.execute(command, words)
        # Then the public main CLI argv survives unchanged except for selected config.
        expected = (*words, '--config', str(config))
        assert validated == [expected]
        assert invocations == [ForegroundCommand(expected)]
        assert result == 7
        assert files.read(CtrlSettings) is None


@pytest.mark.parametrize('words', [
    ('matrix', 'login', '--credentials', 'private.json'),
    ('matrix', 'login', '--matrix-credentials', 'private.json'),
    ('matrix', 'login', '--client-id', '14653128907430852617'),
    ('matrix', 'login', '--trust-mode', 'manual'),
    ('matrix', 'resume'),
    ('matrix', 'resume', '--target-id', 'room'),
    ('matrix', 'resume', '--resume'),
    ('matrix', 'resume', '--migrate-tofu'),
    ('matrix', 'lsid', '--client-id', '14653128907430852617'),
    ('matrix', 'deleteid', '--client-id', '14653128907430852617'),
    ('matrix', 'deleteid'),
])
def test_rejects_matrix_syntax_when_removed_or_missing_selection_is_supplied(
    words: tuple[str, ...],
) -> None:
    # Given an invalid managed identity invocation.
    command = find_command(words)
    assert command is not None
    # When parsing the controller contract; Then reject before child execution.
    with pytest.raises(CommandUsageError):
        local_arguments(command, words)


@pytest.mark.parametrize('held_exit', [False, True])
def test_refuses_delete_without_stopping_when_launch_is_active_or_reservation_is_held(
    tmp_path: Path, held_exit: bool,
) -> None:
    # Given an admitted launch or exited metadata whose physical reservation is still held.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        if held_exit:
            from relay_engine.domain.ctrl_state import CtrlState

            with files.lock() as lock:
                assert isinstance(lock, CtrlLock)
                state = files.read(CtrlState)
                assert state is not None
                files.write(state.model_copy(update={'phase': 'exited'}), lock)
        commands = ControllerCommands(files, CommandParsers(lambda argv: None))
        command = find_command(('matrix', 'deleteid'))
        assert command is not None
        # When delete is attempted; Then neither auto-stop nor a deletion child is admitted.
        with (files.lock('reservation', launch_id=intent.launch_id),
              patch('relay_engine.application.ctrl_commands.run_foreground',
                    side_effect=AssertionError('delete child admitted')),
              patch('signal.pidfd_send_signal', side_effect=AssertionError('auto-stop')),
              pytest.raises(CtrlError) as raised):
            commands.execute(command, ('matrix', 'deleteid', '14653128907430852617',
                                       '-c', intent.config_path))
        assert raised.value.category == 'binding'
        assert files.read(CtrlStopRequest, launch_id=intent.launch_id) is None
