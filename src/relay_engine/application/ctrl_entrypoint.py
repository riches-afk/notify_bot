import sys
from collections.abc import Sequence

from relay_engine.application.ctrl_cold import COLD_COMMANDS, ColdCommands
from relay_engine.application.ctrl_command_reports import command_failure
from relay_engine.application.ctrl_commands import CommandParsers, ControllerCommands
from relay_engine.application.ctrl_forwarding import SessionSelection
from relay_engine.application.ctrl_help import route_help
from relay_engine.application.ctrl_setup import open_setup_files, probe_settings
from relay_engine.application.ctrl_syntax import (
    CommandUsageError,
    LocalArguments,
    local_arguments,
    outer_arguments,
)
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_commands import find_command


def invoke_controller(argv: Sequence[str] | None, parsers: CommandParsers) -> int:
    outer = outer_arguments(argv)
    words = tuple(outer.command)
    if words[:1] == ('--',):
        words = words[1:]
    if words and route_help(words, parsers):
        return 0
    if not words and (not sys.stdin.isatty() or not sys.stdout.isatty()):
        raise CommandUsageError()
    command = find_command(words) if words else None
    if words and command is None:
        raise CommandUsageError()
    arguments = local_arguments(command, words) if command is not None else LocalArguments()
    try:
        if command is not None and command.path in COLD_COMMANDS:
            return ColdCommands(outer.workspace, parsers, SessionSelection(outer.config)).execute(
                command, words,
            )
        with open_setup_files(outer.workspace, lambda files: probe_settings(
            files, command, arguments,
        )) as files:
            if files is None:
                return 1
            commands = ControllerCommands(files, parsers, SessionSelection(
                outer.config,
            ))
            completed = False
            try:
                if command is not None:
                    result = commands.execute(command, words)
                else:
                    from relay_engine.application.ctrl_console import run_console

                    result = run_console(commands)
                completed = True
                return result
            finally:
                primary = None if completed else sys.exception()
                try:
                    commands.reap()
                finally:
                    if primary is not None:
                        raise primary
    except ProcessError as error:
        return command_failure(error)
