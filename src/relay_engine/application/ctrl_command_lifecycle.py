from pathlib import Path
from typing import Literal, assert_never

from relay_engine.application.ctrl_command_reports import (
    ProcessReport,
    lifecycle_report,
    print_process_report,
    print_reload_report,
)
from relay_engine.application.ctrl_forwarding import SessionSelection, selected_defaults
from relay_engine.application.ctrl_preparation import workspace_path
from relay_engine.application.ctrl_recovery import ManagedRecovery
from relay_engine.application.ctrl_reload import ManagedReload, ReloadRequest
from relay_engine.application.ctrl_settings import read_settings
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.application.ctrl_syntax import LocalArguments
from relay_engine.application.operations import read_database_status, read_operation_settings
from relay_engine.contracts.ctrl_process import ProcessController
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_foreground import operation_reservation

type LifecycleCommandKind = Literal['stop', 'wait', 'recover', 'process_status', 'reload']


class CommandLifecycle:
    def __init__(self, files: CtrlFiles, processes: ProcessController,
                 selection: SessionSelection) -> None:
        self.files, self.processes, self.selection = files, processes, selection

    async def execute(self, kind: LifecycleCommandKind, arguments: LocalArguments) -> int:
        recovery = ManagedRecovery(self.files, self.processes)
        match kind:
            case 'process_status':
                result = await recovery.status()
                if result.state is None:
                    defaults = selected_defaults(read_settings(self.files), self.selection)
                    if defaults.config is not None:
                        return print_process_report(await self._external(defaults.config))
                return print_process_report(lifecycle_report(result))
            case 'stop' | 'wait' | 'recover' | 'reload' as mutation:
                with operation_reservation(self.files):
                    match mutation:
                        case 'recover':
                            observed = await recovery.recover()
                        case 'stop':
                            observed = await ManagedStop(self.files, self.processes).stop(
                                wait_seconds=(arguments.wait_seconds or
                                              read_settings(self.files).stop_wait_seconds),
                            )
                        case 'wait':
                            observed = await ManagedStop(self.files, self.processes).wait(
                                wait_seconds=(arguments.wait_seconds or
                                              read_settings(self.files).stop_wait_seconds),
                            )
                        case 'reload':
                            credentials: Path | None | Literal['inherit'] = 'inherit'
                            if arguments.environment_only:
                                credentials = None
                            elif arguments.matrix_credentials is not None:
                                credentials = arguments.matrix_credentials
                            reloaded = await ManagedReload(self.files, self.processes).reload(
                                ReloadRequest(arguments.config, credentials,
                                              arguments.wait_seconds or
                                              read_settings(self.files).stop_wait_seconds),
                            )
                            return print_reload_report(reloaded)
                        case unreachable_mutation:
                            assert_never(unreachable_mutation)
                    return print_process_report(lifecycle_report(observed))
            case unreachable:
                assert_never(unreachable)

    async def _external(self, config: Path) -> ProcessReport:
        try:
            settings = read_operation_settings(workspace_path(self.files, config))
            status = await read_database_status(
                workspace_path(self.files, settings.database),
                busy_timeout_ms=settings.busy_timeout_ms,
            )
        except (ConfigurationError, StorageError):
            return ProcessReport('unknown', next_action='check selected config with status')
        if status.runtime is not None:
            return ProcessReport(
                'external', ready=status.healthy,
                next_action='manage the external Runtime through its original owner',
            )
        return ProcessReport('unknown', next_action='use status to inspect database observations')
