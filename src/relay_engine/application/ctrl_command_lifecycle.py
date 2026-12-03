from collections.abc import Callable
from pathlib import Path
from typing import Literal, assert_never

from relay_engine.application.ctrl_command_reports import (
    ProcessReport,
    command_failure,
    lifecycle_report,
    print_process_report,
    print_reload_report,
)
from relay_engine.application.ctrl_forwarding import SessionSelection, selected_defaults
from relay_engine.application.ctrl_lifecycle_diagnostics import lifecycle_diagnostic
from relay_engine.application.ctrl_preparation import workspace_path
from relay_engine.application.ctrl_recovery import ManagedRecovery
from relay_engine.application.ctrl_reload import ManagedReload, ReloadRequest
from relay_engine.application.ctrl_settings import read_settings
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.application.ctrl_syntax import LocalArguments
from relay_engine.application.operations import (
    FRESHNESS_BUDGET_NS,
    observe_database_status,
    read_operation_settings,
)
from relay_engine.contracts.ctrl_process import ProcessController
from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic, FilesystemDetail, ObservationDetail
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_foreground import operation_reservation
from relay_engine.infrastructure.ctrl_fs_diagnostics import display_resource
from relay_engine.infrastructure.database_binding import inspect_database_binding

type LifecycleCommandKind = Literal['stop', 'wait', 'recover', 'process_status', 'reload']


class CommandLifecycle:
    def __init__(self, files: CtrlFiles, processes: ProcessController,
                 selection: SessionSelection) -> None:
        self.files, self.processes, self.selection = files, processes, selection

    async def execute(
        self, kind: LifecycleCommandKind, arguments: LocalArguments, *,
        prelaunch: Callable[[], bool] | None = None,
    ) -> int:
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
                            request = ReloadRequest(
                                arguments.config,
                                arguments.wait_seconds or
                                read_settings(self.files).stop_wait_seconds,
                            )
                            if prelaunch is not None and not prelaunch():
                                return 1
                            reloaded = await ManagedReload(self.files, self.processes).reload(
                                request,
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
        except ConfigurationError as error:
            command_failure(error)
            return ProcessReport('unknown', next_action='check selected config with status')
        database = workspace_path(self.files, settings.database)
        if inspect_database_binding(database).existing is None:
            return ProcessReport(
                'unknown', next_action='check selected config with status',
                diagnostic=CtrlDiagnostic(
                    stage='observation', operation='stat',
                    resource=display_resource('database', (
                        str(database.relative_to(self.files.workspace.path))
                        if database.is_relative_to(self.files.workspace.path) else None
                    )),
                    detail=FilesystemDetail(code='path_missing', expected_kind='regular',
                                            actual_kind='missing'),
                    os_cause='not_found', next_action='check_configuration',
                ),
            )
        observed = await observe_database_status(database, busy_timeout_ms=settings.busy_timeout_ms)
        status = observed.report
        if status.runtime is not None:
            diagnostic = None
            if not status.healthy:
                age = observed.age_ns
                detail = (ObservationDetail(code='readiness_pending') if age is None else
                          ObservationDetail(
                              code='observation_inconsistent' if age < 0 else 'observation_stale',
                              age_ms=None if age < 0 else age // 1_000_000,
                              budget_ms=FRESHNESS_BUDGET_NS // 1_000_000,
                          ))
                diagnostic = lifecycle_diagnostic(detail, stage='observation')
            return ProcessReport(
                'external', ready=status.healthy,
                next_action='manage the external Runtime through its original owner',
                diagnostic=diagnostic,
            )
        return ProcessReport(
            'unknown', next_action='use status to inspect database observations',
            diagnostic=lifecycle_diagnostic(ObservationDetail(code='observation_unavailable'),
                                            stage='observation'),
        )
