from contextlib import ExitStack
from dataclasses import dataclass, field
from time import time_ns
from types import TracebackType
from typing import Self, assert_never

from relay_engine.application.ctrl_lifecycle_diagnostics import (
    completed_exit,
    lifecycle_diagnostic,
    process_observation,
    with_effects,
)
from relay_engine.application.ctrl_readiness import observe_matching_runtime
from relay_engine.contracts.ctrl_process import (
    ProcessController,
    ProcessError,
    ProcessExit,
    ProcessHandle,
)
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    ObservationDetail,
    ObservedEffects,
    ProcessDetail,
    RecordDetail,
)
from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent, CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError, CtrlPhase
from relay_engine.domain.runtime_status import RuntimeSnapshot
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock


@dataclass(frozen=True, slots=True)
class LifecycleResult:
    state: CtrlState | None
    phase: CtrlPhase
    child: CtrlChild | None = None
    ready: bool = False
    exit: ProcessExit | None = None
    reservation_released: bool = False
    diagnostic: CtrlDiagnostic | None = field(default=None, kw_only=True)

    @property
    def stopped(self) -> bool:
        return self.phase == 'exited' and self.reservation_released


class LockedLifecycle:
    """Observe one launch under the caller's lock, retaining a single verified pidfd."""

    def __init__(self, files: CtrlFiles, processes: ProcessController, lock: CtrlLock) -> None:
        self.files, self.processes, self.lock = files, processes, lock
        self.handles = ExitStack()
        self.handle: ProcessHandle | None = None
        self.exit: ProcessExit | None = None
        self.diagnostic: CtrlDiagnostic | None = None
        self.effects = ObservedEffects(child_spawned=False, signal_sent=False)
        self.state = self.read_state()
        self.intent: CtrlIntent | None = None
        self.child: CtrlChild | None = None
        self.stop_request: CtrlStopRequest | None = None
        if self.state is not None:
            self.intent = files.read(CtrlIntent, launch_id=self.state.launch_id)
            if self.intent is None:
                raise CtrlError('record', diagnostic=lifecycle_diagnostic(
                    RecordDetail(code='record_inconsistent'), 'intent_record', 'observation'))
            self.refresh()

    def close(self) -> None:
        self.handles.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, error_type: type[BaseException] | None, error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.handles.__exit__(error_type, error, traceback)

    def read_state(self) -> CtrlState | None:
        if self.lock.kind != 'controller':
            raise CtrlError('lock')
        with self.files._directory() as directory:
            self.lock.check(directory)
        return self.files.read(CtrlState)

    def refresh(self) -> None:
        current = self.read_state()
        if current is None or self.state is None or current.launch_id != self.state.launch_id:
            raise CtrlError('binding', diagnostic=lifecycle_diagnostic(
                RecordDetail(code='record_binding_mismatch'), 'state_record', 'observation'))
        self.state = current
        child = self.files.read(CtrlChild, launch_id=current.launch_id)
        if self.child is not None and (child is None or child.identity != self.child.identity
                                       or child.reservation != self.child.reservation
                                       or child.effective_uid != self.child.effective_uid):
            raise CtrlError('binding', diagnostic=lifecycle_diagnostic(
                RecordDetail(code='record_inconsistent'), 'child_record', 'observation'))
        self.child = child
        self.stop_request = self.files.read(CtrlStopRequest, launch_id=current.launch_id)

    def released(self) -> bool:
        if self.state is None:
            return True
        with self.files.lock('reservation', launch_id=self.state.launch_id) as reservation:
            if isinstance(reservation, CtrlBusy):
                return False
            if self.child is not None and self.child.reservation != reservation.identity:
                raise CtrlError('binding', diagnostic=lifecycle_diagnostic(
                    RecordDetail(code='record_binding_mismatch'), 'reservation', 'observation'))
            return True

    def phase(self, phase: CtrlPhase) -> CtrlState | None:
        current = self.read_state()
        if current is None:
            return None
        if self.state is None or current.launch_id != self.state.launch_id:
            raise CtrlError('binding')
        if current.phase == phase:
            return current
        updated = CtrlState(
            version=2, workspace=current.workspace, launch_id=current.launch_id,
            operation_id=current.operation_id, operation=current.operation, phase=phase,
            updated_at_ms=time_ns() // 1_000_000, previous_launch_id=current.previous_launch_id,
            interrupted_from=current.phase if phase == 'interrupted' else None,
        )
        self.files.write(updated, self.lock)
        self.effects = self.effects.model_copy(update={'controller_state_written': True})
        self.state = updated
        return updated

    def result(self, phase: CtrlPhase, *, ready: bool = False) -> LifecycleResult:
        released = self.released()
        if ready and released:
            phase, ready = 'unknown', False
            self.diagnostic = lifecycle_diagnostic(
                RecordDetail(code='record_binding_mismatch'), 'reservation', 'observation')
        self.effects = self.effects.model_copy(update={
            'physical_exit': True if self.exit is not None else None,
            'reservation_released': released,
        })
        diagnostic = self.diagnostic
        if diagnostic is None and not ready:
            if self.exit is not None:
                diagnostic = (completed_exit(self.exit, self.effects)
                    if released else lifecycle_diagnostic(
                        ObservationDetail(code='readiness_pending', phase=phase),
                        'reservation', 'stop'))
            elif self.child is None:
                diagnostic = lifecycle_diagnostic(
                    ProcessDetail(code='process_registration_missing'),
                    'child_record', 'registration')
            elif self.stop_request is not None:
                diagnostic = lifecycle_diagnostic(
                    ObservationDetail(code='readiness_pending', phase='stopping'),
                    'stop_record', 'stop')
            else:
                diagnostic = lifecycle_diagnostic(ObservationDetail(code='readiness_pending',
                                                                    phase=phase))
        return LifecycleResult(self.state, phase, self.child, ready, self.exit, released,
                               diagnostic=(None if diagnostic is None else
                                           with_effects(diagnostic, self.effects)))

    async def observe(self, *, readiness: bool = True) -> LifecycleResult:
        if self.state is None:
            return LifecycleResult(None, 'exited', reservation_released=True)
        self.refresh()
        self.diagnostic = None
        released = self.released()
        if self.exit is not None:
            return self.result('exited' if released else 'stopping')
        if self.child is None:
            if released:
                self.exit = ProcessExit(None)
                return self.result('exited')
            return self.result('unknown' if self.stop_request is None else 'stopping')
        if self.intent is None or self.child.identity.boot_id != self.intent.boot_id:
            self.diagnostic = lifecycle_diagnostic(ProcessDetail(code='process_identity_mismatch'),
                                                  'process', 'observation')
            return self.result('unknown')
        if self.handle is None:
            try:
                if released:
                    match self.state.phase:
                        case 'exited':
                            self.exit = ProcessExit(None)
                        case ('prepared' | 'registering' | 'starting' | 'running' | 'stopping'
                              | 'interrupted' | 'unknown'):
                            self.exit = self.processes.observe_exit(self.state.launch_id)
                        case unreachable:
                            assert_never(unreachable)
                    return self.result('exited' if self.exit is not None else 'unknown')
                self.handle = self.handles.enter_context(self.processes.open(self.state.launch_id))
            except ProcessError as error:
                self.diagnostic = process_observation(error)
                match error.category:
                    case 'exited':
                        self.exit = ProcessExit(None)
                    case 'identity':
                        if released or not self.released():
                            return self.result('unknown')
                        try:
                            self.exit = self.processes.observe_exit(self.state.launch_id)
                        except ProcessError as observation_error:
                            match observation_error.category:
                                case 'identity':
                                    return self.result('unknown')
                                case ('capability' | 'spawn' | 'exited' | 'handle' | 'wait'
                                      | 'signal'):
                                    raise
                                case unreachable_observation:
                                    assert_never(unreachable_observation)
                        if self.exit is None:
                            return self.result('unknown')
                    case 'capability' | 'spawn' | 'handle' | 'wait' | 'signal':
                        raise
                    case unreachable_error:
                        assert_never(unreachable_error)
                return self.result('exited' if self.released() else 'stopping')
            if self.handle.identity != self.child.identity:
                raise CtrlError('binding', diagnostic=lifecycle_diagnostic(
                    ProcessDetail(code='process_identity_mismatch'), 'process', 'observation'))
        self.exit = self.handle.wait(0)
        if self.exit is not None:
            return self.result('exited' if self.released() else 'stopping')
        if released:
            return self.result('unknown')
        if self.stop_request is not None:
            return self.result('stopping')
        if not readiness:
            return self.result('starting')
        observed_child = self.child
        ready = False
        if observed_child.readiness is not None:
            match await observe_matching_runtime(self.intent, observed_child):
                case RuntimeSnapshot():
                    ready = True
                case CtrlDiagnostic() as diagnostic:
                    self.diagnostic = diagnostic
                case unreachable_readiness:
                    assert_never(unreachable_readiness)
        else:
            self.diagnostic = lifecycle_diagnostic(ObservationDetail(code='readiness_pending'),
                                                  'child_record')
        self.refresh()
        if ready and self.child != observed_child:
            self.diagnostic = lifecycle_diagnostic(RecordDetail(code='record_inconsistent'),
                                                  'child_record')
        ready = ready and self.child == observed_child and self.stop_request is None
        self.exit = self.handle.wait(0)
        if self.exit is not None:
            return self.result('exited' if self.released() else 'starting')
        return self.result('running' if ready else 'starting', ready=ready)
