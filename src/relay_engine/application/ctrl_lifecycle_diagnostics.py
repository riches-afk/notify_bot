from typing import assert_never

from relay_engine.contracts.ctrl_process import ProcessError, ProcessExit
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticDetail,
    DiagnosticResource,
    FilesystemDetail,
    ObservationDetail,
    ObservedEffects,
    ProcessDetail,
    RecordDetail,
)
from relay_engine.domain.ctrl_diagnostics_codes import (
    DiagnosticStage,
    NextAction,
    ProcessCode,
    ResourceKind,
)
from relay_engine.domain.ctrl_values import CtrlError, CtrlPhase


def lifecycle_diagnostic(
    detail: DiagnosticDetail, resource: ResourceKind = 'observation',
    stage: DiagnosticStage = 'readiness',
) -> CtrlDiagnostic:
    action: NextAction
    match detail:
        case ObservationDetail(code='readiness_pending' | 'observation_deadline'):
            action = 'wait'
        case ObservationDetail():
            action = 'inspect_observation'
        case ProcessDetail():
            action = 'inspect_process'
        case RecordDetail():
            action = 'preserve_records'
        case FilesystemDetail():
            action = 'inspect_permissions'
        case unreachable:
            assert_never(unreachable)
    return CtrlDiagnostic(stage=stage, operation='observe',
                          resource=DiagnosticResource(kind=resource), detail=detail,
                          next_action=action)


def with_effects(diagnostic: CtrlDiagnostic, effects: ObservedEffects) -> CtrlDiagnostic:
    combined = diagnostic.effects.model_copy(update=(
        effects.model_dump(exclude_none=True) | diagnostic.effects.model_dump(exclude_none=True)
    ))
    return (diagnostic if combined == diagnostic.effects else
            diagnostic.model_copy(update={'effects': combined}))


def completed_exit(exited: ProcessExit, effects: ObservedEffects) -> CtrlDiagnostic:
    return with_effects(lifecycle_diagnostic(ProcessDetail(
        code='process_exited', exit_code=exited.exit_code,
    ), 'process', 'observation'), effects.model_copy(update={
        'physical_exit': True, 'reservation_released': True,
    }))


def enrich_lifecycle_error[Error: CtrlError | ProcessError](
    error: Error, diagnostic: CtrlDiagnostic,
) -> Error:
    """Enrich the same exception, retaining the first diagnosis and known leaf effects."""
    current = diagnostic if error.diagnostic is None else error.diagnostic
    error.diagnostic = with_effects(current, diagnostic.effects)
    return error


def retain_failure(error: BaseException | None, diagnostic: CtrlDiagnostic) -> None:
    match error:
        case ProcessError():
            enrich_lifecycle_error(error, with_effects(process_observation(error),
                                                       diagnostic.effects))
        case CtrlError():
            enrich_lifecycle_error(error, diagnostic)
        case None | BaseException():
            return
        case unreachable:
            assert_never(unreachable)


def process_observation(error: ProcessError) -> CtrlDiagnostic:
    if error.diagnostic is not None:
        return error.diagnostic
    code: ProcessCode
    match error.category:
        case 'identity':
            code = 'process_identity_mismatch'
        case 'exited':
            code = 'process_exited'
        case 'capability':
            code = 'process_capability_unavailable'
        case 'spawn':
            code = 'process_spawn_failed'
        case 'handle':
            code = 'process_handle_failed'
        case 'wait':
            code = 'process_wait_failed'
        case 'signal':
            code = 'process_signal_failed'
        case unreachable:
            assert_never(unreachable)
    return lifecycle_diagnostic(ProcessDetail(code=code), 'process', 'observation')


def observation_deadline(
    diagnostic: CtrlDiagnostic | None, phase: CtrlPhase, budget_seconds: float,
) -> CtrlDiagnostic:
    match diagnostic:
        case None | CtrlDiagnostic(detail=ObservationDetail(code='readiness_pending')):
            budget = int(budget_seconds * 1000) if budget_seconds < (2**63 - 1) / 1000 else None
            detail = ObservationDetail(code='observation_deadline', phase=phase, budget_ms=budget)
            return (lifecycle_diagnostic(detail) if diagnostic is None else
                    diagnostic.model_copy(update={
                        'detail': detail, 'operation': 'wait', 'effects': ObservedEffects(),
                    }))
        case CtrlDiagnostic():
            return diagnostic
        case unreachable:
            assert_never(unreachable)
