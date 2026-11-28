import os
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, assert_never

from relay_engine.domain.ctrl_commands import COMMANDS, CommandOption, find_command
from relay_engine.domain.ctrl_lexing import CommandSyntaxError, completion_context


class CandidateSource(Protocol):
    def __call__(self, option: str) -> tuple[str, ...]: ...


@dataclass(frozen=True, slots=True)
class Candidate:
    value: str
    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class CtrlCompletion:
    workspace: Path
    local_candidates: CandidateSource | None = None

    def _paths(self, prefix: str) -> tuple[str, ...]:
        parent, partial = os.path.split(prefix)
        directory = self.workspace / parent
        try:
            with os.scandir(directory) as entries:
                result: list[str] = []
                for entry in entries:
                    if len(result) == 200:
                        break
                    if (entry.name.startswith(partial)
                            and all(char.isprintable() for char in entry.name)):
                        result.append(os.path.join(parent, entry.name)
                                      + ('/' if entry.is_dir() else ''))
                return tuple(sorted(result))
        except OSError:
            return ()

    def _values(self, option: CommandOption, prefix: str) -> tuple[str, ...]:
        match option.value:
            case 'path':
                return self._paths(prefix)
            case 'choice':
                return option.choices
            case 'text':
                if self.local_candidates is not None and option.names[0] in (
                    '--client-id', '--target-id',
                ):
                    return self.local_candidates(option.names[0])
                return ()
            case 'integer' | 'seconds' | None:
                return ()
            case unreachable:
                assert_never(unreachable)

    def complete(self, line: str, cursor: int) -> tuple[Candidate, ...]:
        try:
            context = completion_context(line, cursor)
        except CommandSyntaxError:
            return ()
        before, prefix = context.before, context.prefix
        if before[:1] == ('help',):
            before = before[1:]
        words = tuple(command.path[len(before)] for command in COMMANDS
                      if command.path[:len(before)] == before and len(command.path) > len(before))
        command = find_command(before)
        if command is not None:
            rest = before[len(command.path):]
            pending: CommandOption | None = None
            operands = 0
            for word in rest:
                if pending is not None:
                    pending = None
                    continue
                name, separator, _ = word.partition('=')
                option = next((item for item in command.options if name in item.names), None)
                if option is None:
                    if word.startswith('-'):
                        return ()
                    operands += 1
                elif option.value is not None and not separator:
                    pending = option
            if pending is not None:
                words = self._values(pending, prefix)
            elif '=' in prefix and prefix.startswith('-'):
                name, _, value = prefix.partition('=')
                option = next((item for item in command.options if name in item.names), None)
                words = (tuple(name + '=' + item for item in self._values(option, value))
                         if option else ())
            elif prefix.startswith('-') or not command.operands:
                words += tuple(name for option in command.options for name in option.names)
                words += ('--help',)
            elif operands < len(command.operands) and command.operands[operands] == 'path':
                words = self._paths(prefix)
        return tuple(Candidate(value, shlex.quote(value), context.start, context.end)
                     for value in sorted(set(words)) if value.startswith(prefix))
