import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import assert_never

from relay_engine.application.ctrl_forwarding import (
    SessionSelection,
    forward_arguments,
    onboarding_arguments,
    require_idle,
    selected_defaults,
)
from relay_engine.application.ctrl_help import command_help
from relay_engine.application.ctrl_settings import display_settings, read_settings, save_selection
from relay_engine.application.ctrl_syntax import (
    CommandUsageError,
    local_arguments,
    option_value,
    safely_validate,
)
from relay_engine.contracts.ctrl_process import ProcessController
from relay_engine.domain.ctrl_commands import (
    Command,
    ForegroundCommand,
)
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_foreground import operation_reservation, run_foreground


@dataclass(frozen=True, slots=True)
class CommandParsers:
    legacy: Callable[[Sequence[str]], None]
    onboarding: Callable[[Sequence[str]], None]


class ControllerCommands:
    def __init__(self, files: CtrlFiles, parsers: CommandParsers,
                 selection: SessionSelection | None = None) -> None:
        self.files = files
        self.parsers = parsers
        self.selection = SessionSelection() if selection is None else selection
        self._processes: ProcessController | None = None
        self.confirmation: Callable[[Command, tuple[str, ...]], bool] | None = None

    @property
    def processes(self) -> ProcessController:
        """Retain owned wait statuses; cold commands need not load the process implementation."""
        if self._processes is None:
            from relay_engine.infrastructure.ctrl_process import CtrlProcesses

            self._processes = CtrlProcesses(self.files)
        return self._processes

    def execute(self, command: Command, argv: tuple[str, ...]) -> int:
        try:
            return self._execute(command, argv)
        finally:
            self.reap()

    def reap(self) -> None:
        if self._processes is not None:
            self._processes.reap()

    def _execute(self, command: Command, argv: tuple[str, ...]) -> int:
        match command.kind:
            case 'stop' | 'wait' | 'recover' | 'process_status' | 'reload' as kind:
                from relay_engine.application.ctrl_command_lifecycle import CommandLifecycle

                lifecycle = CommandLifecycle(self.files, self.processes, self.selection)
                return asyncio.run(lifecycle.execute(kind, local_arguments(command, argv)))
            case 'help':
                return command_help(argv[1:], self.parsers)
            case 'logs' | 'history' | 'history_clear' | 'exit':
                from relay_engine.application.ctrl_console_actions import ConsoleActions

                return ConsoleActions(self).execute(command, argv).status
            case ('legacy' | 'onboarding' | 'start' | 'preflight' | 'config_use' |
                  'credentials_use' | 'credentials_clear' | 'settings'):
                return self._selected(command, argv)
            case unreachable:
                assert_never(unreachable)

    def _selected(self, command: Command, argv: tuple[str, ...]) -> int:
        settings = read_settings(self.files)
        defaults = selected_defaults(settings, self.selection)
        match command.kind:
            case 'legacy' | 'onboarding':
                return self._forward(command, argv, defaults)
            case 'help':
                return command_help(argv[1:], self.parsers)
            case ('start' | 'preflight' | 'config_use' | 'credentials_use' |
                  'credentials_clear' | 'settings') as kind:
                arguments = local_arguments(command, argv)
                match kind:
                    case 'config_use' | 'credentials_use':
                        saved = save_selection(self.files, arguments.path,
                                               credentials=kind == 'credentials_use')
                        self.selection = (replace(self.selection, credentials=saved)
                                          if kind == 'credentials_use'
                                          else replace(self.selection, config=saved))
                    case 'credentials_clear':
                        saved = save_selection(self.files, None, credentials=True)
                        self.selection = replace(self.selection, credentials=saved)
                    case 'settings':
                        print(display_settings(settings))
                        return 0
                    case 'start' | 'preflight':
                        config = (arguments.config if arguments.config is not None
                                  else defaults.config)
                        if config is None:
                            raise CommandUsageError()
                        credentials = (None if arguments.environment_only else
                                       arguments.matrix_credentials if arguments.matrix_credentials
                                       is not None else defaults.credentials)
                        match kind:
                            case 'preflight':
                                from relay_engine.application.ctrl_preparation import prepare_start

                                prepare_start(self.files, config, matrix_credentials=credentials)
                                print('local preflight passed; provider startup is unverified')
                                return 0
                            case 'start':
                                from relay_engine.application.ctrl_command_reports import (
                                    print_process_report,
                                    start_report,
                                )
                                from relay_engine.application.ctrl_start import (
                                    ManagedStart,
                                    StartRequest,
                                )

                                request = StartRequest(
                                    config, credentials,
                                    arguments.wait_seconds or settings.start_wait_seconds,
                                )
                                with operation_reservation(self.files):
                                    result = asyncio.run(ManagedStart(
                                        self.files, self.processes,
                                    ).start(request))
                                print_process_report(start_report(result))
                                return 0 if result.ready else 1
                            case unreachable_start:
                                assert_never(unreachable_start)
                    case unreachable_local:
                        assert_never(unreachable_local)
                print('selection saved')
                return 0
            case ('stop' | 'wait' | 'recover' | 'process_status' | 'reload' |
                  'logs' | 'history' | 'history_clear' | 'exit'):
                raise CommandUsageError()
            case unreachable:
                assert_never(unreachable)

    def _forward(self, command: Command, argv: tuple[str, ...], defaults: SessionSelection) -> int:
        forwarded = forward_arguments(command, argv, defaults)
        onboarding = command.kind == 'onboarding'
        if onboarding:
            forwarded = onboarding_arguments(forwarded)
        safely_validate(self.parsers.onboarding if onboarding else self.parsers.legacy, forwarded)
        if (command.confirm and self.confirmation is not None
                and not self.confirmation(command, forwarded)):
            print('operation cancelled')
            return 1
        workspace = Path(self.files.workspace.path)
        invocation = ForegroundCommand(forwarded, 'onboarding' if onboarding else 'legacy')
        if command.requires_idle:
            with operation_reservation(self.files) as descriptor:
                require_idle(self.files)
                result = run_foreground(workspace, invocation, descriptor)
        else:
            result = run_foreground(workspace, invocation)
        if onboarding and result == 0:
            output = option_value(forwarded, ('--credentials',))
            assert output is not None
            saved = save_selection(self.files, Path(output), credentials=True)
            self.selection = replace(self.selection, credentials=saved)
        return result
