import asyncio
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import assert_never

from relay_engine.application.ctrl_forwarding import (
    SessionSelection,
    forward_arguments,
    require_idle,
    selected_defaults,
)
from relay_engine.application.ctrl_help import command_help
from relay_engine.application.ctrl_settings import display_settings, read_settings, save_selection
from relay_engine.application.ctrl_setup_config import (
    SetupContinuation,
    SetupKind,
    setup_configuration,
)
from relay_engine.application.ctrl_syntax import (
    CommandUsageError,
    local_arguments,
    safely_validate,
)
from relay_engine.contracts.ctrl_process import ProcessController
from relay_engine.domain.ctrl_commands import (
    Command,
    ForegroundCommand,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_foreground import operation_reservation, run_foreground


@dataclass(frozen=True, slots=True)
class CommandParsers:
    legacy: Callable[[Sequence[str]], None]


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
        completed = False
        try:
            result = self._execute(command, argv)
            completed = True
            return result
        finally:
            primary = None if completed else sys.exception()
            try:
                self.reap()
            finally:
                if primary is not None:
                    raise primary

    def reap(self) -> None:
        if self._processes is not None:
            self._processes.reap()

    def _execute(self, command: Command, argv: tuple[str, ...]) -> int:
        match command.kind:
            case 'stop' | 'wait' | 'recover' | 'process_status' | 'reload' as kind:
                arguments = local_arguments(command, argv)
                continuation = None
                match kind:
                    case 'reload':
                        from relay_engine.application.ctrl_reload_diagnostics import (
                            ReloadDiagnostics,
                        )

                        diagnostics = ReloadDiagnostics()
                        try:
                            continuation = setup_configuration(
                                self.files, arguments.config, 'reload',
                            )
                        except (CtrlError, ConfigurationError, ValueConstraintError) as error:
                            diagnostics.failure(error)
                            raise
                        if continuation is None:
                            return 1
                    case 'stop' | 'wait' | 'recover' | 'process_status':
                        pass
                    case unreachable_kind:
                        assert_never(unreachable_kind)
                from relay_engine.application.ctrl_command_lifecycle import CommandLifecycle

                lifecycle = CommandLifecycle(self.files, self.processes, self.selection)
                return asyncio.run(lifecycle.execute(kind, arguments, prelaunch=continuation))
            case 'help':
                return command_help(argv[1:], self.parsers)
            case 'logs' | 'history' | 'history_clear' | 'exit':
                from relay_engine.application.ctrl_console_actions import ConsoleActions

                return ConsoleActions(self).execute(command, argv).status
            case 'legacy' | 'start' | 'preflight' | 'config_use' | 'settings':
                return self._selected(command, argv)
            case unreachable:
                assert_never(unreachable)

    def _selected(self, command: Command, argv: tuple[str, ...]) -> int:
        settings = read_settings(self.files)
        defaults = selected_defaults(settings, self.selection)
        match command.kind:
            case 'legacy':
                return self._forward(command, argv, defaults)
            case 'help':
                return command_help(argv[1:], self.parsers)
            case ('start' | 'preflight' | 'config_use' | 'settings') as kind:
                arguments = local_arguments(command, argv)
                match kind:
                    case 'config_use':
                        saved = save_selection(self.files, arguments.path)
                        self.selection = replace(self.selection, config=saved)
                    case 'settings':
                        print(display_settings(settings))
                        return 0
                    case 'start' | 'preflight':
                        config = (arguments.config if arguments.config is not None
                                  else defaults.config)
                        if config is None:
                            raise CommandUsageError()
                        match kind:
                            case 'preflight':
                                from relay_engine.application.ctrl_preparation import prepare_start

                                prepare_start(self.files, config)
                                print('local preflight passed; provider startup is unverified')
                                return 0
                            case 'start':
                                continuation = setup_configuration(self.files, config, 'start')
                                if continuation is None:
                                    return 1
                                from relay_engine.application.ctrl_command_reports import (
                                    print_process_report,
                                    start_report,
                                )
                                from relay_engine.application.ctrl_start import (
                                    ManagedStart,
                                    StartRequest,
                                )

                                request = StartRequest(
                                    config,
                                    arguments.wait_seconds or settings.start_wait_seconds,
                                )
                                with operation_reservation(self.files):
                                    if not continuation():
                                        return 1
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
        arguments = local_arguments(command, forwarded)
        safely_validate(self.parsers.legacy, forwarded)
        setup_modes: dict[tuple[str, ...], SetupKind] = {
            ('run',): 'run', ('matrix', 'login'): 'matrix', ('matrix', 'resume'): 'matrix',
        }
        setup_kind = setup_modes.get(command.path)
        continuation: SetupContinuation | None = None
        if setup_kind is not None:
            require_idle(self.files)
            continuation = setup_configuration(self.files, arguments.config, setup_kind)
            if continuation is None:
                return 1
        if (command.confirm and self.confirmation is not None
                and not self.confirmation(command, forwarded)):
            print('operation cancelled')
            return 1
        workspace = Path(self.files.workspace.path)
        invocation = ForegroundCommand(forwarded)
        if command.requires_idle:
            with operation_reservation(self.files) as descriptor:
                require_idle(self.files)
                if continuation is not None and not continuation():
                    return 1
                result = run_foreground(workspace, invocation, descriptor)
        else:
            result = run_foreground(workspace, invocation)
        return result
