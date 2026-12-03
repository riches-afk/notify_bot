import json
import os
import sys
from pathlib import Path

from relay_engine.application.ctrl_command_reports import command_failure
from relay_engine.application.ctrl_commands import ControllerCommands
from relay_engine.application.ctrl_console_actions import ConsoleActions, ConsoleOutcome
from relay_engine.application.ctrl_forwarding import selected_defaults
from relay_engine.application.ctrl_help import route_help
from relay_engine.application.ctrl_settings import read_settings, select_reference
from relay_engine.application.ctrl_syntax import CommandUsageError, option_value, syntax_failure
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_commands import Command, find_command
from relay_engine.domain.ctrl_lexing import CommandSyntaxError, execution_argv
from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.infrastructure.ctrl_completion import CtrlCompletion
from relay_engine.infrastructure.ctrl_local_candidates import LocalCandidates
from relay_engine.infrastructure.ctrl_terminal import CtrlTerminal


class ControllerConsole:
    """Sequence synchronous input and foreground dispatch without an enclosing event loop."""

    def __init__(self, commands: ControllerCommands) -> None:
        self.commands = commands
        self.workspace = Path(commands.files.workspace.path)
        self.terminal = CtrlTerminal(commands.files, CtrlCompletion(self.workspace))
        self.actions = ConsoleActions(commands, self.terminal)

    def _confirm(self, command: Command, argv: tuple[str, ...]) -> bool:
        config = option_value(argv, ('-c', '--config'))
        if config is None:
            raise CommandUsageError()
        selected = select_reference(self.commands.files, Path(config))
        print('Confirm ' + json.dumps({'operation': ' '.join(command.path),
                                     'config': os.path.relpath(selected, self.workspace)},
                                    ensure_ascii=True))
        return self.terminal.confirm('Proceed for this selected configuration? [y/N]: ')

    def _completion(self) -> None:
        defaults = selected_defaults(read_settings(self.commands.files), self.commands.selection)
        candidates = (None if defaults.config is None else
                      LocalCandidates(self.workspace / defaults.config))
        self.terminal.completion = CtrlCompletion(self.workspace, candidates)

    def _submit(self, line: str) -> ConsoleOutcome:
        words = execution_argv(line)
        if not words or route_help(words, self.commands.parsers):
            return ConsoleOutcome(0)
        command = find_command(words)
        if command is None:
            raise CommandUsageError()
        return self.actions.execute(command, words)

    def run(self) -> int:
        self.commands.confirmation = self._confirm
        state = self.commands.files.read(CtrlState)
        if state is not None and state.phase == 'interrupted':
            print('interrupted operation recorded; use process status and explicit recover')
        try:
            while True:
                try:
                    self._completion()
                    line = self.terminal.read_command()
                except EOFError:
                    return self.actions.leave().status
                except KeyboardInterrupt:
                    continue
                except (CtrlError, ConfigurationError, ValueConstraintError) as error:
                    return command_failure(error)
                completed = False
                try:
                    try:
                        result = self._submit(line)
                        if result.leave:
                            completed = True
                            return result.status
                    except CommandSyntaxError as error:
                        print(str(error), file=sys.stderr)
                    except CommandUsageError:
                        syntax_failure()
                    except SystemExit as error:
                        if error.code != 0:
                            syntax_failure()
                    except (
                        CtrlError, ProcessError, ConfigurationError, ValueConstraintError,
                    ) as error:
                        command_failure(error)
                    except KeyboardInterrupt:
                        print('controller observation interrupted; use process status and wait; '
                              'no command was replayed', file=sys.stderr)
                    completed = True
                finally:
                    primary = None if completed else sys.exception()
                    line = ''
                    try:
                        self.commands.reap()
                    finally:
                        if primary is not None:
                            raise primary
        finally:
            self.commands.confirmation = None


def run_console(commands: ControllerCommands) -> int:
    return ControllerConsole(commands).run()
