import asyncio
import sys
from contextlib import nullcontext
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from time import time_ns
from typing import assert_never

from relay_engine.application.ctrl_lifecycle_diagnostics import (
    completed_exit,
    lifecycle_diagnostic,
    observation_deadline,
    process_observation,
    retain_failure,
    with_effects,
)
from relay_engine.application.ctrl_preparation import (
    prepare_start,
    workspace_path,
)
from relay_engine.application.ctrl_readiness import observe_start_readiness
from relay_engine.contracts.ctrl_process import (
    ChildProcess,
    ProcessController,
    ProcessError,
    ProcessExit,
)
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    ObservationDetail,
    ObservedEffects,
    RecordDetail,
)
from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent, CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError, CtrlPhase
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_process import CtrlProcesses


@dataclass(frozen=True, slots=True)
class StartRequest:
    config_path: Path
    wait_seconds: float = 30

    def __post_init__(self) -> None:
        if not isfinite(self.wait_seconds) or self.wait_seconds <= 0:
            raise ValueConstraintError('startup wait must be positive finite seconds')


@dataclass(frozen=True, slots=True)
class StartResult:
    state: CtrlState
    ready: bool = False
    child: CtrlChild | None = None
    exit: ProcessExit | None = None
    diagnostic: CtrlDiagnostic | None = field(default=None, kw_only=True)


class ManagedStart:
    def __init__(self, files: CtrlFiles, processes: ProcessController | None = None) -> None:
        self.files = files
        self.processes = CtrlProcesses(files) if processes is None else processes
        self.effects = ObservedEffects(child_spawned=False, signal_sent=False)

    def _phase(self, state: CtrlState, phase: CtrlPhase, lock: CtrlLock) -> CtrlState:
        updated = CtrlState(
            version=2, workspace=state.workspace, launch_id=state.launch_id,
            operation_id=state.operation_id, operation=state.operation, phase=phase,
            updated_at_ms=time_ns() // 1_000_000, previous_launch_id=state.previous_launch_id,
            interrupted_from=state.phase if phase == 'interrupted' else None,
        )
        self.files.write(updated, lock)
        self.effects = self.effects.model_copy(update={'controller_state_written': True})
        return updated

    def _existing(self, state: CtrlState, request: StartRequest) -> None:
        intent = self.files.read(CtrlIntent, launch_id=state.launch_id)
        if intent is None:
            raise CtrlError('record', diagnostic=lifecycle_diagnostic(
                RecordDetail(code='record_inconsistent'), 'intent_record'))
        if intent.config_path != str(workspace_path(self.files, request.config_path)):
            raise CtrlError('binding', diagnostic=lifecycle_diagnostic(
                RecordDetail(code='record_binding_mismatch'), 'config_file', 'configuration'))
        with self.files.lock('reservation', launch_id=state.launch_id) as reservation:
            self.effects = self.effects.model_copy(update={
                'reservation_released': not isinstance(reservation, CtrlBusy),
            })

    def _settle(
        self, state: CtrlState, phase: CtrlPhase, lock: CtrlLock | None = None,
    ) -> CtrlState:
        with nullcontext(lock) if lock is not None else self.files.lock() as held:
            if isinstance(held, CtrlBusy):
                return state
            current = self.files.read(CtrlState)
            if current is None or current.launch_id != state.launch_id:
                raise CtrlError('binding')
            if current.operation_id != state.operation_id:
                return current
            if self.files.read(CtrlStopRequest, launch_id=state.launch_id) is not None:
                return current
            return self._phase(current, phase, held)

    def _interrupt(self, state: CtrlState, lock: CtrlLock | None = None) -> None:
        with nullcontext(lock) if lock is not None else self.files.lock() as held:
            if isinstance(held, CtrlBusy):
                return
            current = self.files.read(CtrlState)
            if (current is not None and current.launch_id == state.launch_id
                    and current.operation_id == state.operation_id
                    and current.phase != 'interrupted'):
                self._phase(current, 'interrupted', held)

    async def _observe(
        self, state: CtrlState, owned: ChildProcess | None, *, deadline: float,
        lock: CtrlLock | None = None,
    ) -> StartResult:
        loop = asyncio.get_running_loop()
        budget = max(0, deadline - loop.time())
        while True:
            if owned is not None:
                exited = owned.wait(0)
                if exited is not None:
                    with self.files.lock('reservation', launch_id=state.launch_id) as reservation:
                        if not isinstance(reservation, CtrlBusy):
                            return StartResult(self._settle(state, 'exited', lock), exit=exited,
                                               diagnostic=completed_exit(exited, self.effects))
            try:
                readiness = await observe_start_readiness(
                    self.files, self.processes, state.launch_id,
                )
            except ProcessError as error:
                match error.category:
                    case 'identity' | 'exited':
                        readiness = process_observation(error)
                    case 'capability' | 'spawn' | 'handle' | 'wait' | 'signal':
                        raise
                    case unreachable:
                        assert_never(unreachable)
            child: CtrlChild | None
            diagnostic: CtrlDiagnostic | None
            match readiness:
                case CtrlDiagnostic() as diagnostic:
                    child = None
                case CtrlChild() as child:
                    diagnostic = None
                case unreachable_readiness:
                    assert_never(unreachable_readiness)
            remaining = deadline - loop.time()
            if remaining <= 0:
                return StartResult(
                    state, child=self.files.read(CtrlChild, launch_id=state.launch_id),
                    diagnostic=with_effects(observation_deadline(diagnostic, state.phase, budget),
                                            self.effects),
                )
            if child is not None:
                observed = state if owned is None else self._settle(state, 'running', lock)
                if self.files.read(CtrlStopRequest, launch_id=state.launch_id) is None:
                    return StartResult(observed, True, child)
            await asyncio.sleep(min(remaining, 0.05))

    def _launch_locked(
        self, lock: CtrlLock, intent: CtrlIntent, *, previous_launch_id: str | None = None,
    ) -> tuple[CtrlState, ChildProcess]:
        state = CtrlState(
            version=2, workspace=self.files.workspace, launch_id=intent.launch_id,
            operation_id=intent.operation_id,
            operation='start' if previous_launch_id is None else 'reload', phase='prepared',
            updated_at_ms=time_ns() // 1_000_000, previous_launch_id=previous_launch_id,
        )
        completed = False
        try:
            self.files.create_launch(intent.launch_id, lock)
            self.files.write(intent, lock)
            self.files.write(state, lock)
            self.effects = self.effects.model_copy(update={'controller_state_written': True})
            state = self._phase(state, 'registering', lock)
            self.effects = self.effects.model_copy(update={'child_spawned': None})
            owned = self.processes.spawn(intent.launch_id)
            self.effects = self.effects.model_copy(update={'child_spawned': True})
            state = self._phase(state, 'starting', lock)
            completed = True
            return state, owned
        finally:
            if not completed:
                primary = sys.exception()
                retain_failure(primary, with_effects(lifecycle_diagnostic(
                    ObservationDetail(code='observation_unavailable'), 'process', 'spawn'),
                    self.effects))
                try:
                    self._interrupt(state, lock)
                finally:
                    if primary is not None:
                        raise primary

    async def start_prepared_locked(
        self, lock: CtrlLock, intent: CtrlIntent, *, deadline: float, previous_launch_id: str,
    ) -> StartResult:
        """Launch an already preflighted replacement under the retained transaction lock."""
        state, owned = self._launch_locked(lock, intent, previous_launch_id=previous_launch_id)
        completed = False
        try:
            result = await self._observe(state, owned, deadline=deadline, lock=lock)
            completed = True
            return result
        finally:
            if not completed:
                primary = sys.exception()
                retain_failure(primary, with_effects(lifecycle_diagnostic(
                    ObservationDetail(code='observation_unavailable')), self.effects))
                try:
                    self._interrupt(state, lock)
                finally:
                    if primary is not None:
                        raise primary

    async def start(self, request: StartRequest) -> StartResult:
        state: CtrlState | None = None
        owned: ChildProcess | None = None
        created = False
        completed = False
        self.effects = ObservedEffects(child_spawned=False, signal_sent=False)
        try:
            with self.files.lock() as lock:
                if isinstance(lock, CtrlBusy):
                    raise CtrlError('lock')
                state = self.files.read(CtrlState)
                if state is not None and state.phase != 'exited':
                    self._existing(state, request)
                else:
                    if state is not None:
                        with self.files.lock('reservation',
                                             launch_id=state.launch_id) as reservation:
                            if isinstance(reservation, CtrlBusy):
                                raise CtrlError('binding')
                    self.processes.preflight()
                    intent = prepare_start(self.files, request.config_path)
                    state, owned = self._launch_locked(lock, intent)
                    created = True
            result = await self._observe(
                state, owned, deadline=asyncio.get_running_loop().time() + request.wait_seconds,
            )
            completed = True
            return result
        finally:
            if not completed and created and state is not None:
                primary = sys.exception()
                retain_failure(primary, with_effects(lifecycle_diagnostic(
                    ObservationDetail(code='observation_unavailable')), self.effects))
                try:
                    self._interrupt(state)
                finally:
                    if primary is not None:
                        raise primary
