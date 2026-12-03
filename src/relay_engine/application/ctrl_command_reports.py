from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal, assert_never

from relay_engine.application.cli_diagnostics import cli_error_report
from relay_engine.application.ctrl_diagnostics import diagnostic_report
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic, DiagnosticResource
from relay_engine.domain.ctrl_diagnostics_codes import next_action_text
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import JsonValue

if TYPE_CHECKING:
    from relay_engine.application.ctrl_lifecycle import LifecycleResult
    from relay_engine.application.ctrl_reload import ReloadResult
    from relay_engine.application.ctrl_start import StartResult

type ProcessPhase = Literal['pending', 'running', 'stopping', 'exited', 'unknown', 'external']


@dataclass(frozen=True, slots=True)
class ProcessReport:
    process: ProcessPhase
    launch_id: str | None = None
    ready: bool = False
    stopped: bool = False
    physical_exit: bool = False
    reservation_released: bool = False
    exit_code: int | Literal['unknown'] = 'unknown'
    next_action: str | None = None
    diagnostic: CtrlDiagnostic | None = field(default=None, kw_only=True)
    log_reference: DiagnosticResource | None = field(default=None, kw_only=True)


def lifecycle_report(result: LifecycleResult) -> ProcessReport:
    action: str | None
    if result.ready:
        phase: ProcessPhase = 'running'
        action = None
    elif result.stopped:
        phase, action = 'exited', 'start'
    else:
        match result.phase:
            case 'prepared' | 'registering' | 'starting':
                phase, action = 'pending', 'wait'
            case 'stopping':
                phase, action = 'stopping', 'wait'
            case 'running' | 'exited' | 'interrupted' | 'unknown':
                phase, action = 'unknown', 'recover'
            case unreachable:
                assert_never(unreachable)
    return ProcessReport(
        phase, None if result.state is None else result.state.launch_id,
        result.ready, result.stopped, result.exit is not None, result.reservation_released,
        ('unknown' if result.exit is None or result.exit.exit_code is None
         else result.exit.exit_code),
        action,
        diagnostic=result.diagnostic,
        log_reference=(None if result.ready or result.state is None else DiagnosticResource(
            kind='log_file',
            path=f'runtime/notify_bot_ctrl/launches/{result.state.launch_id}/output.log',
        )),
    )


def start_report(result: StartResult) -> ProcessReport:
    from relay_engine.application.ctrl_lifecycle import LifecycleResult

    return lifecycle_report(LifecycleResult(
        result.state, result.state.phase, result.child, result.ready, result.exit,
        reservation_released=result.exit is not None,
        diagnostic=result.diagnostic,
    ))


def _process_report(report: ProcessReport) -> dict[str, JsonValue]:
    value: dict[str, JsonValue] = {
        'process': report.process, 'launch_id': report.launch_id, 'ready': report.ready,
        'stopped': report.stopped, 'physical_exit': report.physical_exit,
        'reservation_released': report.reservation_released, 'exit_code': report.exit_code,
        'next_action': report.next_action,
    }
    if report.diagnostic is not None:
        value['diagnostic'] = diagnostic_report(report.diagnostic)
    if report.log_reference is not None:
        value['log_reference'] = report.log_reference.model_dump(mode='json', exclude_none=True)
    return value


def print_process_report(report: ProcessReport) -> int:
    print(json.dumps(_process_report(report), ensure_ascii=True))
    return 0 if report.ready or report.stopped else 1


def print_reload_report(result: ReloadResult) -> int:
    report = (lifecycle_report(result.previous) if result.replacement is None
              else start_report(result.replacement))
    print(json.dumps({
        **_process_report(replace(report, next_action=result.action)),
        'previous': _process_report(lifecycle_report(result.previous)),
        'replacement_ready': result.ready,
    }, ensure_ascii=True))
    return 0 if result.ready else 1


def command_failure(
    error: CtrlError | ProcessError | ConfigurationError | ValueConstraintError | StorageError,
) -> int:
    category: str
    diagnostic: CtrlDiagnostic | None = None
    match error:
        case CtrlError(category=category, diagnostic=diagnostic):
            match category:
                case 'lock':
                    action = 'wait for the current controller or foreground operation to exit'
                case 'record':
                    action = 'preserve controller records; inspect metadata version and provenance'
                case 'ownership':
                    action = 'preserve files; inspect private file ownership, modes and links'
                case 'workspace':
                    action = 'use the original pinned workspace; preserve its records'
                case 'publication':
                    action = 'inspect local storage; then use recover without replaying the command'
                case 'binding':
                    action = ('use process status and recover; '
                              'stop before selecting a different binding')
                case unreachable_category:
                    assert_never(unreachable_category)
        case ProcessError(category=process_category, diagnostic=diagnostic):
            category = 'process_' + process_category
            match process_category:
                case 'capability':
                    action = 'provide working Linux pidfd support before managed operations'
                case 'spawn':
                    action = 'use recover to inspect the reserved launch before an explicit retry'
                case 'identity' | 'exited' | 'handle':
                    action = ('preserve records; use process status and recover; '
                              'never signal a guessed PID')
                case 'wait' | 'signal':
                    action = 'use process status and wait; shutdown may remain in progress'
                case unreachable_process:
                    assert_never(unreachable_process)
        case ConfigurationError(diagnostic=diagnostic):
            category = 'configuration'
            action = 'check explicit config and credential selections with config preflight'
        case ValueConstraintError(diagnostic=diagnostic):
            category = 'value'
            action = 'review command options with help before retrying'
        case StorageError():
            category = 'storage'
            action = 'preserve database files; inspect storage with status'
        case unreachable:
            assert_never(unreachable)
    report: dict[str, JsonValue] = {'result': 'failed', 'category': category, 'next_action': action}
    match error:
        case ConfigurationError() | ValueConstraintError() | StorageError():
            report['diagnostic'] = cli_error_report(error)
        case CtrlError() | ProcessError():
            if diagnostic is not None:
                report['diagnostic'] = diagnostic_report(diagnostic)
        case unreachable_error:
            assert_never(unreachable_error)
    if diagnostic is not None and diagnostic.next_action is not None:
        report['next_action'] = next_action_text(diagnostic.next_action)
    print(json.dumps(report), file=sys.stderr)
    return 1
