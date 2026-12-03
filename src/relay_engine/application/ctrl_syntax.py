import argparse
import sys
from collections.abc import Callable, Sequence
from contextlib import redirect_stderr
from dataclasses import dataclass
from io import StringIO
from math import isfinite
from pathlib import Path
from typing import NoReturn, assert_never
from unicodedata import category

from relay_engine.domain.ctrl_commands import COMMANDS, Command, command_guidance


@dataclass(slots=True)
class CommandUsageError(Exception):
    def __str__(self) -> str:
        return 'invalid command syntax; use help for the selected command'


class SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise CommandUsageError()


class OuterArguments(argparse.Namespace):
    workspace: Path
    config: Path | None
    command: list[str]


class LocalArguments(argparse.Namespace):
    config: Path | None = None
    wait_seconds: float | None = None
    lines: int = 100
    follow: bool = False
    stop: bool = False
    path: Path


def _path(raw: str) -> Path:
    if '://' in raw or any(category(char).startswith('C') for char in raw):
        raise CommandUsageError()
    return Path(raw)


def outer_arguments(argv: Sequence[str] | None) -> OuterArguments:
    parser = SafeParser(
        prog='notify_bot_ctrl', allow_abbrev=False,
        description='Workspace-bound controller commands and interactive console.',
        epilog='Commands:\n' + '\n'.join(' '.join(c.path) + ': ' + c.summary for c in COMMANDS),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--workspace', type=_path, default=Path.cwd(), metavar='DIR')
    parser.add_argument('-c', '--config', type=_path, metavar='PATH')
    parser.add_argument('command', nargs=argparse.REMAINDER, metavar='COMMAND')
    return parser.parse_args(argv, namespace=OuterArguments())


def _seconds(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise CommandUsageError() from None
    if not isfinite(value) or value <= 0:
        raise CommandUsageError()
    return value


def _limit(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise CommandUsageError() from None
    if not 1 <= value <= 1000:
        raise CommandUsageError()
    return value


def local_arguments(command: Command, argv: tuple[str, ...]) -> LocalArguments:
    parser = SafeParser(prog='notify_bot_ctrl ' + ' '.join(command.path),
                        description=command.summary, allow_abbrev=False,
                        epilog=command_guidance(command),
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    for option in command.options:
        match option.value:
            case 'path':
                parser.add_argument(*option.names, type=_path, metavar='PATH',
                                    required=option.required)
            case 'seconds':
                parser.add_argument(*option.names, type=_seconds, metavar='N',
                                    required=option.required)
            case 'integer':
                parser.add_argument(*option.names, type=_limit, metavar='N',
                                    required=option.required)
            case 'text':
                parser.add_argument(*option.names, required=option.required)
            case 'choice':
                parser.add_argument(*option.names, choices=option.choices, required=option.required)
            case None:
                parser.add_argument(*option.names, action='store_true', required=option.required)
            case unreachable:
                assert_never(unreachable)
    for operand in command.operands:
        parser.add_argument(operand, type=_path if operand == 'path' else str)
    parsed = parser.parse_args(argv[len(command.path):], namespace=LocalArguments())
    if command.kind == 'exit' and parsed.wait_seconds is not None and not parsed.stop:
        raise CommandUsageError()
    return parsed


def safely_validate(validate: Callable[[Sequence[str]], None], argv: tuple[str, ...]) -> None:
    try:
        with redirect_stderr(StringIO()):
            validate(argv)
    except SystemExit as error:
        if error.code == 0:
            raise
        raise CommandUsageError() from None


def option_value(argv: tuple[str, ...], names: tuple[str, ...]) -> str | None:
    selected: str | None = None
    index = 0
    while index < len(argv):
        word = argv[index]
        if word == '--':
            break
        for name in names:
            if word == name or (word.startswith('--') and name.startswith(word)):
                if index + 1 == len(argv):
                    raise CommandUsageError()
                index += 1
                selected = argv[index]
                break
            if word.startswith(name + '=') or (name == '-c' and word.startswith('-c')):
                selected = word[len(name):].removeprefix('=')
                break
            prefix, separator, value = word.partition('=')
            if separator and prefix.startswith('--') and name.startswith(prefix):
                selected = value
                break
        index += 1
    return selected


def insert_options(argv: tuple[str, ...], options: tuple[str, ...]) -> tuple[str, ...]:
    index = argv.index('--') if '--' in argv else len(argv)
    return (*argv[:index], *options, *argv[index:])


def syntax_failure() -> int:
    print('usage: notify_bot_ctrl [--workspace DIR] [-c PATH] COMMAND',
          file=sys.stderr)
    print(str(CommandUsageError()), file=sys.stderr)
    return 2
