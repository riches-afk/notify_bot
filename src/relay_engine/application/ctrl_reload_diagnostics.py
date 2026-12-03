from dataclasses import replace
from typing import Literal, assert_never

from relay_engine.application.ctrl_lifecycle import LifecycleResult
from relay_engine.application.ctrl_lifecycle_diagnostics import (
    lifecycle_diagnostic,
    observation_deadline,
    process_observation,
    with_effects,
)
from relay_engine.application.ctrl_start import StartResult
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    ObservationDetail,
    ObservedEffects,
    ProcessDetail,
    RecordDetail,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError


class ReloadDiagnostics:
    """Accumulate observed reload effects without changing persisted lifecycle records."""

    def __init__(self) -> None:
        self.stage: Literal[
            'reload_before_stop', 'reload_stop', 'reload_after_stop', 'reload_replacement',
        ] = 'reload_before_stop'
        self.effects = ObservedEffects(
            child_spawned=False, signal_sent=False, replacement_started=False,
            stop_request_written=False,
        )

    def annotate(self, diagnostic: CtrlDiagnostic) -> CtrlDiagnostic:
        enriched = with_effects(diagnostic, self.effects)
        effects = enriched.effects.model_copy(update={
            'previous_stopped': self.effects.previous_stopped,
            'replacement_started': self.effects.replacement_started,
            'stop_request_written': self.effects.stop_request_written,
        })
        match self.stage:
            case 'reload_replacement':
                effects = effects.model_copy(update={'signal_sent': self.effects.signal_sent})
            case 'reload_before_stop' | 'reload_stop' | 'reload_after_stop':
                pass
            case unreachable:
                assert_never(unreachable)
        return enriched.model_copy(update={'stage': self.stage, 'effects': effects})

    def lifecycle(self, result: LifecycleResult) -> LifecycleResult:
        return replace(result, diagnostic=(None if result.diagnostic is None else
                                          self.annotate(result.diagnostic)))

    def expired(self, result: LifecycleResult, budget: float) -> LifecycleResult:
        previous = result.diagnostic
        match previous:
            case CtrlDiagnostic(detail=ProcessDetail(code='process_exited'), os_cause=None):
                if result.stopped:
                    previous = None
            case CtrlDiagnostic() | None:
                pass
            case unreachable:
                assert_never(unreachable)
        diagnostic = observation_deadline(previous, result.phase, budget)
        if result.stopped:
            diagnostic = diagnostic.model_copy(update={'next_action': 'start'})
        return replace(result, diagnostic=self.annotate(diagnostic))

    def stopped(self, result: LifecycleResult) -> None:
        effects = self.effects if result.diagnostic is None else result.diagnostic.effects
        self.effects = self.effects.model_copy(update={
            'signal_sent': effects.signal_sent,
            'physical_exit': True if result.exit is not None else None,
            'reservation_released': result.reservation_released,
            'previous_stopped': True if result.stopped else None,
        })

    def replacing(self) -> None:
        self.stage = 'reload_replacement'
        self.effects = self.effects.model_copy(update={
            'physical_exit': None, 'reservation_released': None,
        })

    def spawned(self, effects: ObservedEffects) -> None:
        self.effects = self.effects.model_copy(update={
            'child_spawned': effects.child_spawned,
            'replacement_started': effects.child_spawned,
            'controller_state_written': (effects.controller_state_written
                                         if effects.controller_state_written is not None
                                         else self.effects.controller_state_written),
        })

    def replacement(self, result: StartResult) -> StartResult:
        return replace(result, diagnostic=(None if result.diagnostic is None else
                                          self.annotate(result.diagnostic)))

    def failure(
        self, error: CtrlError | ProcessError | ConfigurationError | ValueConstraintError,
    ) -> None:
        match error:
            case ProcessError():
                diagnostic = process_observation(error)
            case CtrlError(category='binding', diagnostic=None):
                diagnostic = lifecycle_diagnostic(RecordDetail(code='record_binding_mismatch'),
                                                  'config_file', 'configuration')
            case CtrlError() | ConfigurationError() | ValueConstraintError():
                diagnostic = (lifecycle_diagnostic(ObservationDetail(
                    code='observation_unavailable'), 'config_file', 'configuration')
                    if error.diagnostic is None else error.diagnostic)
            case unreachable:
                assert_never(unreachable)
        diagnostic = self.annotate(diagnostic)
        match error:
            case CtrlError(category='binding') | ConfigurationError() | ValueConstraintError():
                match self.effects.replacement_started:
                    case False:
                        diagnostic = diagnostic.model_copy(update={
                            'next_action': ('check_configuration_then_start'
                                            if self.effects.previous_stopped
                                            else 'check_configuration'),
                        })
                    case True | None:
                        diagnostic = diagnostic.model_copy(update={'next_action': 'recover'})
                    case unreachable_replacement:
                        assert_never(unreachable_replacement)
            case CtrlError() | ProcessError():
                pass
            case unreachable_error:
                assert_never(unreachable_error)
        error.diagnostic = diagnostic
