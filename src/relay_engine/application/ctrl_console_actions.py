from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, assert_never

from relay_engine.application.ctrl_command_reports import command_failure
from relay_engine.application.ctrl_syntax import LocalArguments, local_arguments
from relay_engine.domain.ctrl_commands import Command, find_command
from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_history import CtrlHistory
from relay_engine.infrastructure.ctrl_logs import open_current_log

if TYPE_CHECKING:
    from relay_engine.application.ctrl_commands import ControllerCommands
    from relay_engine.infrastructure.ctrl_terminal import CtrlTerminal


@dataclass(frozen=True, slots=True)
class ConsoleOutcome:
    status: int
    leave: bool = False


def _write(text: str) -> None:
    print(text, end='', flush=True)


class ConsoleActions:
    def __init__(self, commands: ControllerCommands, terminal: CtrlTerminal | None = None) -> None:
        self.commands = commands
        self.terminal = terminal

    def leave(self) -> ConsoleOutcome:
        try:
            state = self.commands.files.read(CtrlState)
        except CtrlError as error:
            command_failure(error)
            print('managed launch may still be active; reopen and use process status or recover')
        else:
            if state is not None and state.phase != 'exited':
                print('managed launch may still be active; '
                      'reopen and use process status or recover')
        return ConsoleOutcome(0, True)

    def _exit(self, arguments: LocalArguments) -> ConsoleOutcome:
        if not arguments.stop:
            return self.leave()
        command = find_command(('stop',))
        assert command is not None
        argv = ('stop',) if arguments.wait_seconds is None else (
            'stop', '--wait-seconds', str(arguments.wait_seconds),
        )
        status = self.commands.execute(command, argv)
        if status:
            print('shutdown is incomplete; use wait before exit --stop')
        return ConsoleOutcome(status, status == 0)

    def execute(self, command: Command, argv: tuple[str, ...]) -> ConsoleOutcome:
        match command.kind:
            case 'history' | 'history_clear' | 'logs' | 'exit' as action:
                arguments = local_arguments(command, argv)
                match action:
                    case 'exit':
                        return self._exit(arguments)
                    case 'history':
                        lines = (CtrlHistory(self.commands.files).read() if self.terminal is None
                                 else self.terminal.history_lines())
                        for line in lines:
                            print(line)
                    case 'history_clear':
                        if self.terminal is None:
                            CtrlHistory(self.commands.files).clear()
                        else:
                            self.terminal.clear_history()
                        print('history cleared')
                    case 'logs':
                        with open_current_log(self.commands.files) as log:
                            if log is None:
                                print('no recorded launch output')
                            elif arguments.follow:
                                log.follow(_write, arguments.lines)
                                print()
                            else:
                                text = log.tail(arguments.lines)
                                print(text, end='' if text.endswith('\n') or not text else '\n',
                                      flush=True)
                    case unreachable_action:
                        assert_never(unreachable_action)
                return ConsoleOutcome(0)
            case ('legacy' | 'start' | 'preflight' | 'config_use' | 'credentials_use' |
                  'credentials_clear' | 'settings' | 'onboarding' | 'help' | 'stop' | 'wait' |
                  'recover' | 'process_status' | 'reload'):
                return ConsoleOutcome(self.commands.execute(command, argv))
            case unreachable:
                assert_never(unreachable)
