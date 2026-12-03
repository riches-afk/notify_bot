import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import assert_never

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    ObservationDetail,
    ObservedEffects,
    ProcessDetail,
    RecordDetail,
    normalize_os_cause,
)
from relay_engine.domain.ctrl_diagnostics_codes import (
    DiagnosticOperation,
    DiagnosticStage,
    NextAction,
    ProcessCode,
)


def process_diagnostic(
    code: ProcessCode, operation: DiagnosticOperation, error: OSError | None = None,
) -> CtrlDiagnostic:
    stage: DiagnosticStage
    action: NextAction = 'inspect_process'
    effects = ObservedEffects()
    match code:
        case 'process_capability_unavailable':
            stage, action = 'spawn', 'check_capabilities'
            effects = ObservedEffects(child_spawned=False, signal_sent=False)
        case 'process_spawn_failed':
            stage = 'spawn'
        case 'process_identity_mismatch' | 'process_registration_missing':
            stage = 'registration'
        case 'process_exited':
            stage = 'registration'
            effects = ObservedEffects(physical_exit=True)
        case 'process_handle_failed' | 'process_wait_failed':
            stage = 'controller'
        case 'process_signal_failed':
            stage = 'stop'
        case unreachable:
            assert_never(unreachable)
    return CtrlDiagnostic(
        stage=stage, operation=operation, resource=DiagnosticResource(kind='process'),
        detail=ProcessDetail(code=code), effects=effects, next_action=action,
        os_cause=None if error is None else normalize_os_cause(error),
    )


def identity_unavailable(stage: DiagnosticStage, error: OSError | None = None) -> CtrlDiagnostic:
    return CtrlDiagnostic(
        stage=stage, operation='identity', resource=DiagnosticResource(kind='procfs'),
        detail=ObservationDetail(code='observation_unavailable'), next_action='inspect_process',
        os_cause=None if error is None else normalize_os_cause(error),
    )


def reservation_diagnostic(
    operation: DiagnosticOperation, error: OSError | None = None,
) -> CtrlDiagnostic:
    return CtrlDiagnostic(
        stage='reservation', operation=operation, resource=DiagnosticResource(kind='reservation'),
        detail=(RecordDetail(code='record_binding_mismatch') if error is None
                else ProcessDetail(code='process_handle_failed')),
        os_cause=None if error is None else normalize_os_cause(error),
        next_action='inspect_process',
    )


@contextmanager
def process_descriptor(descriptor: int) -> Iterator[None]:
    """Close once, preserving a failure from this scope rather than an ambient handled error."""
    completed = False
    try:
        yield
        completed = True
    finally:
        primary = None if completed else sys.exception()
        try:
            os.close(descriptor)
        except OSError as error:
            if primary is None:
                raise ProcessError('handle', diagnostic=process_diagnostic(
                    'process_handle_failed', 'close', error)) from None
