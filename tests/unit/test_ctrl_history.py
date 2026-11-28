from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from typing import assert_never

import pytest

from relay_engine.application.ctrl_forwarding import (
    SessionSelection,
    forward_arguments,
    onboarding_arguments,
)
from relay_engine.application.ctrl_syntax import CommandUsageError
from relay_engine.application.matrix_onboarding_cli import parse_arguments
from relay_engine.cli_arguments import build_parser
from relay_engine.domain.ctrl_commands import COMMANDS, Command, CommandOption
from relay_engine.domain.ctrl_history_policy import admitted_history


@pytest.mark.parametrize('line', [
    'start', 'status', 'help dlq requeue', 'queue list --limit 20 --status retry',
    'queue list --limit=20 --status=retry', 'start --wait-seconds 0.25',
    'health', 'dlq list --limit 10', 'process status', 'stop --wait-seconds 1',
    'help', 'help dlq', 'help matrix trust', 'matrix inspect --help',
    'history', 'history clear', 'logs --lines 100 --follow', 'exit', 'quit --stop',
    'exit --stop --wait-seconds 1',
])
def test_admits_whole_line_when_all_values_are_catalog_numeric_or_enum(line: str) -> None:
    # Given a recognized command with no free operands.
    # When admission is evaluated; Then retain the original executable line.
    assert admitted_history(line) == line


@pytest.mark.parametrize('line', [
    'CANARY', 'status CANARY', 'status -c CANARY', 'config use CANARY',
    'dlq requeue CANARY', 'dlq requeue', 'help CANARY', 'queue list --status CANARY',
    'queue list --limit CANARY', 'queue list --limit 0', 'queue list --limit 1001',
    'queue list --limit', 'start --wait-seconds nan', 'start --wait-seconds inf',
    'start --wait-seconds 0', 'matrix trust --ed25519 CANARY', 'status;start',
    'status\nstart', 'status\x1b', 'status --unknown', 'queue list --status retry CANARY',
    'db backup', 'matrix inspect', 'matrix provision', 'matrix provision --resume',
    'matrix devices', 'matrix trust', 'matrix untrust', 'matrix login', 'matrix resume',
    'matrix login --trust-mode sas',
    'exit --wait-seconds 1', 'exit --stop --wait-seconds nan', 'logs --lines 1001',
    'help dlq req', 'help matrix unknown', 'help dlq requeue CANARY', 'help status --unknown',
])
def test_omits_entire_line_when_sensitive_unknown_or_invalid_input_exists(line: str) -> None:
    # Given a secret, invalid value or incomplete command.
    # When admission is evaluated; Then no partial template survives.
    assert admitted_history(line) is None


def _complete_arguments(command: Command, config: Path,
                        omitted: CommandOption | None = None) -> tuple[str, ...]:
    words = list(command.path)
    for option in command.options:
        if option == omitted:
            continue
        match option.value:
            case 'path':
                value = str(config)
            case 'text':
                value = 'local_selection'
            case 'seconds' | 'integer':
                value = '1'
            case 'choice':
                value = option.choices[0]
            case None:
                continue
            case unreachable:
                assert_never(unreachable)
        words.extend((option.names[0], value))
    words.extend('local_selection' for _ in command.operands)
    return tuple(words)


def _parse_forwarded(command: Command, argv: tuple[str, ...], config: Path) -> None:
    forwarded = forward_arguments(command, argv, SessionSelection(config))
    match command.kind:
        case 'legacy':
            build_parser().parse_args(forwarded)
        case 'onboarding':
            parse_arguments(list(onboarding_arguments(forwarded)))
        case ('start' | 'preflight' | 'config_use' | 'credentials_use' | 'credentials_clear' |
              'settings' | 'help' | 'stop' | 'wait' | 'recover' | 'process_status' | 'reload' |
              'logs' | 'history' | 'history_clear' | 'exit'):
            raise AssertionError('expected an existing forwarded command')
        case unreachable:
            assert_never(unreachable)


@pytest.mark.parametrize(('command', 'omitted'), [
    pytest.param(command, option, id=' '.join((*command.path, option.names[0])))
    for command in COMMANDS if command.kind in ('legacy', 'onboarding')
    for option in command.options
])
def test_required_metadata_matches_public_parser_when_one_option_is_omitted(
    tmp_path: Path, command: Command, omitted: CommandOption,
) -> None:
    # Given complete arguments accepted by the real parser with selected config defaults.
    config = tmp_path / 'config.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/unused.db}\n')
    _parse_forwarded(command, _complete_arguments(command, config), config)
    # When one catalog option is omitted after session defaults are applied.
    with redirect_stderr(StringIO()):
        try:
            _parse_forwarded(command, _complete_arguments(command, config, omitted), config)
        except SystemExit as error:
            assert error.code == 2
            required = True
        except CommandUsageError:
            required = True
        else:
            required = False
    # Then independent parser behavior agrees with the shared metadata, including optional targets.
    assert omitted.required is required
