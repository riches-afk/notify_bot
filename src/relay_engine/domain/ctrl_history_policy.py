import math
from typing import Final, assert_never
from unicodedata import category

from relay_engine.domain.ctrl_commands import COMMANDS, CommandOption, find_command
from relay_engine.domain.ctrl_lexing import CommandSyntaxError, execution_argv

HISTORY_LIMIT: Final = 200
MAX_HISTORY_CHARS: Final = 1024


def _safe_value(option: CommandOption, value: str) -> bool:
    match option.value:
        case 'integer':
            try:
                number = int(value)
            except ValueError:
                return False
            return value.isascii() and 1 <= number <= 1000
        case 'seconds':
            try:
                seconds = float(value)
            except ValueError:
                return False
            return value.isascii() and math.isfinite(seconds) and seconds > 0
        case 'choice':
            return value in option.choices
        case 'path' | 'text' | None:
            return False
        case unreachable:
            assert_never(unreachable)


def admitted_history(line: str) -> str | None:
    """Admit the whole executable line or nothing, including legacy loaded input."""
    if (not line or len(line) > MAX_HISTORY_CHARS
            or any(category(char).startswith('C') for char in line)):
        return None
    try:
        argv = execution_argv(line)
    except CommandSyntaxError:
        return None
    command = find_command(argv)
    if command is None:
        return None
    rest = argv[len(command.path):]
    if command.path == ('help',):
        return line if any(item.path[:len(rest)] == rest for item in COMMANDS) else None
    if command.operands:
        return None
    supplied: set[CommandOption] = set()
    index = 0
    while index < len(rest):
        name, separator, attached = rest[index].partition('=')
        if name in ('--help', '-h') and not separator and len(rest) == 1:
            return line
        option = next((item for item in command.options if name in item.names), None)
        if option is None:
            return None
        if option.value is None:
            if separator:
                return None
        else:
            if not separator:
                index += 1
                if index == len(rest):
                    return None
                attached = rest[index]
            if not _safe_value(option, attached):
                return None
        supplied.add(option)
        index += 1
    names = {name for option in supplied for name in option.names}
    return line if (all(not option.required or option in supplied for option in command.options)
                    and all(set(option.requires) <= names for option in supplied)) else None
