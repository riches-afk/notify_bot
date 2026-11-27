from collections.abc import Sequence
from pathlib import Path

from relay_engine.application.ctrl_commands import CommandParsers, ControllerCommands
from relay_engine.application.ctrl_forwarding import SessionSelection
from relay_engine.application.matrix_onboarding_cli import parse_arguments
from relay_engine.cli_arguments import build_parser
from relay_engine.domain.ctrl_commands import find_command
from relay_engine.infrastructure.ctrl_files import open_ctrl_files


def legacy(words: Sequence[str]) -> None:
    build_parser().parse_args(words)


def onboarding(words: Sequence[str]) -> None:
    parse_arguments(list(words))


def execute(commands: ControllerCommands, *words: str) -> int:
    command = find_command(words)
    assert command is not None
    return commands.execute(command, words)


def test_uses_new_config_when_explicit_selection_replaces_session_override(tmp_path: Path) -> None:
    # Given a live dispatcher with an invalid outer override and a valid local replacement.
    config = tmp_path / 'selected.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/unused.db}\n')
    with open_ctrl_files(tmp_path, create=True) as files:
        commands = ControllerCommands(files, CommandParsers(legacy, onboarding),
                                      SessionSelection(tmp_path / 'missing.yaml'))
        # When explicit config use precedes actual local preflight in the same session.
        assert execute(commands, 'config', 'use', str(config)) == 0
        # Then preflight reads the new selection and creates no engine database.
        assert execute(commands, 'config', 'preflight') == 0
        assert not (tmp_path / 'runtime/unused.db').exists()


def test_clears_current_credential_override_when_reference_is_explicitly_cleared(
    tmp_path: Path,
) -> None:
    # Given a valid environment-only config and an invalid outer credential override.
    config = tmp_path / 'config.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/unused.db}\n')
    with open_ctrl_files(tmp_path, create=True) as files:
        commands = ControllerCommands(files, CommandParsers(legacy, onboarding), SessionSelection(
            config, tmp_path / 'missing-credentials.json',
        ))
        # When explicit clear precedes a real preflight; Then the old override is not consumed.
        assert execute(commands, 'credentials', 'clear') == 0
        assert execute(commands, 'config', 'preflight') == 0
        assert commands.selection.credentials is None
