from __future__ import annotations

from typing import TYPE_CHECKING, assert_never

from relay_engine.application.ctrl_syntax import CommandUsageError, local_arguments, safely_validate
from relay_engine.domain.ctrl_commands import COMMANDS, Command, command_guidance, find_command

if TYPE_CHECKING:
    from relay_engine.application.ctrl_commands import CommandParsers


def command_usage(command: Command, argv: tuple[str, ...], parsers: CommandParsers) -> int:
    print(command.summary)
    match command.kind:
        case 'legacy':
            print(command_guidance(command))
            safely_validate(parsers.legacy, argv)
        case 'onboarding':
            print(command_guidance(command))
            safely_validate(parsers.onboarding, argv[2:])
        case 'help':
            print('help [COMMAND ...]: show catalog or existing command usage.')
        case ('start' | 'preflight' | 'config_use' | 'credentials_use' | 'credentials_clear' |
              'settings' | 'stop' | 'wait' | 'recover' | 'process_status' | 'reload' |
              'logs' | 'history' | 'history_clear' | 'exit'):
            local_arguments(command, argv)
        case unreachable:
            assert_never(unreachable)
    return 0


def command_help(argv: tuple[str, ...], parsers: CommandParsers) -> int:
    if not argv:
        for root in dict.fromkeys(command.path[0] for command in COMMANDS):
            print(root + ':')
            print('\n'.join('  ' + ' '.join(command.path) + ': ' + command.summary
                            for command in COMMANDS if command.path[0] == root))
        return 0
    command = find_command(argv)
    group = tuple(c for c in COMMANDS if c.path[:len(argv)] == argv and c.path != argv)
    if group:
        print('\n'.join(' '.join(c.path) + ': ' + c.summary for c in group))
    if command is None:
        if not group:
            raise CommandUsageError()
        if any(c.kind == 'legacy' for c in group):
            safely_validate(parsers.legacy, (*argv, '--help'))
        return 0
    if argv != command.path:
        raise CommandUsageError()
    return command_usage(command, (*argv, '--help'), parsers)


def route_help(words: tuple[str, ...], parsers: CommandParsers) -> bool:
    if words[:1] == ('help',):
        command_help(words[1:], parsers)
        return True
    boundary = words.index('--') if '--' in words else len(words)
    if not any(word in ('--help', '-h') for word in words[:boundary]):
        return False
    command = find_command(words)
    if command is None:
        command_help(words[:-1], parsers)
    else:
        command_usage(command, words, parsers)
    return True
