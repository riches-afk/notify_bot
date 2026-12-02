from collections.abc import Sequence
from pathlib import Path

from relay_engine.application.ctrl_commands import CommandParsers, ControllerCommands
from relay_engine.application.ctrl_forwarding import SessionSelection
from relay_engine.cli_arguments import build_parser
from relay_engine.domain.ctrl_commands import find_command
from relay_engine.infrastructure.ctrl_files import open_ctrl_files


def legacy(words: Sequence[str]) -> None:
    build_parser().parse_args(words)


def execute(commands: ControllerCommands, *words: str) -> int:
    command = find_command(words)
    assert command is not None
    return commands.execute(command, words)


def test_uses_new_config_when_explicit_selection_replaces_session_override(tmp_path: Path) -> None:
    # Given a live dispatcher with an invalid outer override and a valid local replacement.
    config = tmp_path / 'selected.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/unused.db}\n')
    with open_ctrl_files(tmp_path, create=True) as files:
        commands = ControllerCommands(files, CommandParsers(legacy),
                                      SessionSelection(tmp_path / 'missing.yaml'))
        # When explicit config use precedes actual local preflight in the same session.
        assert execute(commands, 'config', 'use', str(config)) == 0
        # Then preflight reads the new selection and creates no engine database.
        assert execute(commands, 'config', 'preflight') == 0
        assert not (tmp_path / 'runtime/unused.db').exists()


def test_rejects_removed_selection_when_console_dispatches_credentials_command(
    tmp_path: Path,
) -> None:
    # Given a valid config and a live controller dispatcher.
    config = tmp_path / 'config.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/unused.db}\n')
    with open_ctrl_files(tmp_path, create=True) as files:
        commands = ControllerCommands(files, CommandParsers(legacy), SessionSelection(config))
        # When resolving the removed command; Then no credential selection is available.
        assert find_command(('credentials', 'clear')) is None
        assert execute(commands, 'config', 'preflight') == 0
