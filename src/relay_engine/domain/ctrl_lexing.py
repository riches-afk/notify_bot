from dataclasses import dataclass
from typing import Final

MAX_COMMAND_CHARS: Final = 8192


@dataclass(slots=True)
class CommandSyntaxError(Exception):
    def __str__(self) -> str:
        return 'Enter one complete command without shell evaluation.'


@dataclass(frozen=True, slots=True)
class CommandToken:
    value: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class CompletionContext:
    before: tuple[str, ...]
    prefix: str
    start: int
    end: int


def command_tokens(line: str, *, tolerant: bool = False) -> tuple[CommandToken, ...]:
    """Preserve raw token boundaries while decoding quotes; never evaluate input."""
    if len(line) > MAX_COMMAND_CHARS or any(
        ord(char) < 32 and char != '\t' or ord(char) == 127 for char in line
    ):
        raise CommandSyntaxError()
    result: list[CommandToken] = []
    index = 0
    while index < len(line):
        if line[index].isspace():
            index += 1
            continue
        start = index
        value = ''
        quote = ''
        while index < len(line):
            char = line[index]
            if not quote and char.isspace():
                break
            if char == '\\' and quote != "'":
                index += 1
                if index == len(line):
                    if not tolerant:
                        raise CommandSyntaxError()
                    break
                escaped = line[index]
                if quote == '"' and escaped not in '\\"$`':
                    value += '\\'
                value += escaped
            elif char == quote:
                quote = ''
            elif not quote and char in "'\"":
                quote = char
            else:
                if not quote and char in '|&;<>($)`!':
                    raise CommandSyntaxError()
                value += char
            index += 1
        if quote and not tolerant:
            raise CommandSyntaxError()
        result.append(CommandToken(value, start, index))
    return tuple(result)


def execution_argv(line: str) -> tuple[str, ...]:
    argv = tuple(token.value for token in command_tokens(line))
    if argv and argv[0] == 'eval':
        raise CommandSyntaxError()
    return argv


def completion_context(line: str, cursor: int) -> CompletionContext:
    if not 0 <= cursor <= len(line):
        raise CommandSyntaxError()
    tokens = command_tokens(line, tolerant=True)
    for index, token in enumerate(tokens):
        if token.start <= cursor <= token.end:
            partial = command_tokens(line[token.start:cursor], tolerant=True)
            return CompletionContext(tuple(item.value for item in tokens[:index]),
                                     partial[0].value if partial else '', token.start, token.end)
    return CompletionContext(tuple(item.value for item in tokens if item.end < cursor),
                             '', cursor, cursor)
