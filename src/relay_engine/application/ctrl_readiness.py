from typing import assert_never

from relay_engine.application.ctrl_lifecycle_diagnostics import lifecycle_diagnostic
from relay_engine.application.ctrl_preparation import intended_database
from relay_engine.application.operations import FRESHNESS_BUDGET_NS, observe_database_status
from relay_engine.contracts.ctrl_process import ProcessController
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    ObservationDetail,
    ObservedEffects,
    ProcessDetail,
    RecordDetail,
)
from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.runtime_status import RuntimeSnapshot
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.database_binding import inspect_database_binding

type RuntimeReadiness = RuntimeSnapshot | CtrlDiagnostic
type StartReadiness = CtrlChild | CtrlDiagnostic


async def matching_runtime(
    intent: CtrlIntent, child: CtrlChild, *, expected: RuntimeSnapshot | None = None,
) -> RuntimeSnapshot | None:
    match await observe_matching_runtime(intent, child, expected=expected):
        case RuntimeSnapshot() as runtime:
            return runtime
        case CtrlDiagnostic():
            return None
        case unreachable:
            assert_never(unreachable)


async def observe_matching_runtime(
    intent: CtrlIntent, child: CtrlChild, *, expected: RuntimeSnapshot | None = None,
) -> RuntimeReadiness:
    binding = intended_database(intent)
    current = inspect_database_binding(binding.path)
    if (current.parent != binding.parent or current.existing is None
            or (binding.existing is not None and current.existing != binding.existing)
            or (child.readiness is not None and current.existing != child.readiness.database)):
        return lifecycle_diagnostic(RecordDetail(code='record_binding_mismatch'), 'database')
    observed = await observe_database_status(binding.path)
    report = observed.report
    runtime = report.runtime
    if runtime is None:
        return lifecycle_diagnostic(ObservationDetail(code='observation_unavailable'))
    if not report.healthy:
        age = observed.age_ns
        if age is not None:
            return lifecycle_diagnostic(ObservationDetail(
                code='observation_inconsistent' if age < 0 else 'observation_stale',
                age_ms=None if age < 0 else age // 1_000_000,
                budget_ms=FRESHNESS_BUDGET_NS // 1_000_000,
            ))
        return lifecycle_diagnostic(ObservationDetail(code='readiness_pending'))
    if runtime.identity != child.identity:
        return lifecycle_diagnostic(ProcessDetail(code='process_identity_mismatch'), 'process')
    if (runtime.database != current.existing
            or inspect_database_binding(binding.path) != current):
        return lifecycle_diagnostic(RecordDetail(code='record_binding_mismatch'), 'database')
    if expected is not None:
        if runtime.identity != expected.identity:
            return lifecycle_diagnostic(ProcessDetail(code='process_identity_mismatch'), 'process')
        if runtime.database != expected.database:
            return lifecycle_diagnostic(RecordDetail(code='record_binding_mismatch'), 'database')
        if runtime.run_id != expected.run_id:
            return lifecycle_diagnostic(RecordDetail(code='record_binding_mismatch'))
    if child.readiness is not None:
        if runtime.database != child.readiness.database:
            return lifecycle_diagnostic(RecordDetail(code='record_binding_mismatch'), 'database')
        if runtime.run_id != child.readiness.run_id:
            return lifecycle_diagnostic(RecordDetail(code='record_binding_mismatch'))
    return runtime


async def read_start_readiness(
    files: CtrlFiles, processes: ProcessController, launch_id: str,
) -> CtrlChild | None:
    match await observe_start_readiness(files, processes, launch_id):
        case CtrlChild() as child:
            return child
        case CtrlDiagnostic():
            return None
        case unreachable:
            assert_never(unreachable)


async def observe_start_readiness(
    files: CtrlFiles, processes: ProcessController, launch_id: str,
) -> StartReadiness:
    intent = files.read(CtrlIntent, launch_id=launch_id)
    child = files.read(CtrlChild, launch_id=launch_id)
    if intent is None:
        raise CtrlError('record', diagnostic=lifecycle_diagnostic(
            RecordDetail(code='record_inconsistent'), 'intent_record'))
    if child is None:
        return lifecycle_diagnostic(ProcessDetail(code='process_registration_missing'),
                                    'child_record', 'registration')
    if child.readiness is None:
        return lifecycle_diagnostic(ObservationDetail(code='readiness_pending'), 'child_record')
    if files.read(CtrlStopRequest, launch_id=launch_id) is not None:
        return lifecycle_diagnostic(ObservationDetail(code='readiness_pending', phase='stopping'),
                                    'stop_record', 'stop')
    with processes.open(launch_id) as handle:
        if handle.identity != child.identity:
            return lifecycle_diagnostic(ProcessDetail(code='process_identity_mismatch'), 'process')
        match await observe_matching_runtime(intent, child):
            case CtrlDiagnostic() as diagnostic:
                return diagnostic
            case RuntimeSnapshot():
                pass
            case unreachable:
                assert_never(unreachable)
        if files.read(CtrlChild, launch_id=launch_id) != child:
            return lifecycle_diagnostic(RecordDetail(code='record_inconsistent'), 'child_record')
        if files.read(CtrlStopRequest, launch_id=launch_id) is not None:
            return lifecycle_diagnostic(
                ObservationDetail(code='readiness_pending', phase='stopping'),
                'stop_record', 'stop')
        exited = handle.wait(0)
        if exited is not None:
            return lifecycle_diagnostic(ProcessDetail(
                code='process_exited', exit_code=exited.exit_code,
            ), 'process').model_copy(update={'effects': ObservedEffects(physical_exit=True)})
    return child
