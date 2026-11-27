import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

from relay_engine.application.ctrl_forwarding import (
    SessionSelection,
    forward_arguments,
    onboarding_arguments,
    require_idle,
    selected_defaults,
)
from relay_engine.application.ctrl_settings import display_settings, read_settings, save_selection
from relay_engine.application.ctrl_syntax import (
    CommandUsageError,
    local_arguments,
    option_value,
    outer_arguments,
    safely_validate,
)
from relay_engine.contracts.ctrl_process import ProcessController, ProcessError
from relay_engine.domain.ctrl_commands import (
    COMMANDS,
    Command,
    ForegroundCommand,
    command_guidance,
    find_command,
)
from relay_engine.infrastructure.ctrl_files import CtrlFiles, open_ctrl_files
from relay_engine.infrastructure.ctrl_foreground import operation_reservation, run_foreground


@dataclass(frozen=True, slots=True)
class CommandParsers:
    legacy: Callable[[Sequence[str]], None]
    onboarding: Callable[[Sequence[str]], None]


def command_help(argv: tuple[str, ...], parsers: CommandParsers) -> int:
    if not argv:
        for root in dict.fromkeys(command.path[0] for command in COMMANDS):
            print(root + ':')
            print('\n'.join('  ' + ' '.join(command.path) + ': ' + command.summary
                            for command in COMMANDS if command.path[0] == root))
        return 0
    command = find_command(argv)
    if command is None:
        group = tuple(c for c in COMMANDS if c.path[:len(argv)] == argv)
        if group:
            print('\n'.join(' '.join(c.path) + ': ' + c.summary for c in group))
            if any(c.kind == 'legacy' for c in group):
                safely_validate(parsers.legacy, (*argv, '--help'))
            return 0
        raise CommandUsageError()
    if argv != command.path:
        raise CommandUsageError()
    print(command.summary)
    match command.kind:
        case 'legacy':
            print(command_guidance(command))
            safely_validate(parsers.legacy, (*argv, '--help'))
        case 'onboarding':
            print(command_guidance(command))
            safely_validate(parsers.onboarding, ('--help',))
        case 'help':
            print('help [COMMAND ...]: show catalog or existing command usage.')
        case ('start' | 'preflight' | 'config_use' | 'credentials_use' |
              'credentials_clear' | 'settings' | 'stop' | 'wait' | 'recover' |
              'process_status' | 'reload'):
            local_arguments(command, (*argv, '--help'))
        case unreachable:
            assert_never(unreachable)
    return 0


class ControllerCommands:
    def __init__(self, files: CtrlFiles, parsers: CommandParsers,
                 selection: SessionSelection | None = None) -> None:
        self.files = files
        self.parsers = parsers
        self.selection = SessionSelection() if selection is None else selection
        self._processes: ProcessController | None = None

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
                        save_selection(self.files, arguments.path,
                                       credentials=kind == 'credentials_use')
                    case 'credentials_clear':
                        save_selection(self.files, None, credentials=True)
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
            case 'stop' | 'wait' | 'recover' | 'process_status' | 'reload':
                raise CommandUsageError()
            case unreachable:
                assert_never(unreachable)

    def _forward(self, command: Command, argv: tuple[str, ...], defaults: SessionSelection) -> int:
        forwarded = forward_arguments(command, argv, defaults)
        onboarding = command.kind == 'onboarding'
        if onboarding:
            forwarded = onboarding_arguments(forwarded)
        safely_validate(self.parsers.onboarding if onboarding else self.parsers.legacy, forwarded)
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
            save_selection(self.files, Path(output), credentials=True)
        return result


def invoke_controller(argv: Sequence[str] | None, parsers: CommandParsers) -> int:
    outer = outer_arguments(argv)
    words = tuple(outer.command)
    if words[:1] == ('--',):
        words = words[1:]
    if not words:
        raise CommandUsageError()
    if words[:1] == ('help',):
        return command_help(words[1:], parsers)
    command = find_command(words)
    boundary = words.index('--') if '--' in words else len(words)
    if any(word in ('--help', '-h') for word in words[:boundary]):
        if command is None:
            return command_help(words[:-1], parsers)
        print(command.summary)
        match command.kind:
            case 'legacy':
                print(command_guidance(command))
                safely_validate(parsers.legacy, words)
            case 'onboarding':
                print(command_guidance(command))
                safely_validate(parsers.onboarding, words[2:])
            case 'help':
                return command_help((), parsers)
            case ('start' | 'preflight' | 'config_use' | 'credentials_use' |
                  'credentials_clear' | 'settings' | 'stop' | 'wait' | 'recover' |
                  'process_status' | 'reload'):
                local_arguments(command, words)
            case unreachable:
                assert_never(unreachable)
        return 0
    if command is None:
        raise CommandUsageError()
    try:
        with open_ctrl_files(outer.workspace, create=True) as files:
            return ControllerCommands(files, parsers, SessionSelection(
                outer.config, outer.matrix_credentials,
            )).execute(command, words)
    except ProcessError as error:
        from relay_engine.application.ctrl_command_reports import command_failure

        return command_failure(error)
