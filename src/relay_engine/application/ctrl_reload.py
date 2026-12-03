import sys
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from time import monotonic, time_ns
from typing import Literal, assert_never

from relay_engine.application.ctrl_lifecycle import LifecycleResult, LockedLifecycle
from relay_engine.application.ctrl_lifecycle_diagnostics import lifecycle_diagnostic
from relay_engine.application.ctrl_preparation import (
    intended_database,
    prepare_start,
)
from relay_engine.application.ctrl_recovery import ManagedRecovery
from relay_engine.application.ctrl_reload_diagnostics import ReloadDiagnostics
from relay_engine.application.ctrl_start import ManagedStart, StartResult
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.contracts.ctrl_process import ProcessController, ProcessError
from relay_engine.domain.ctrl_diagnostics import RecordDetail
from relay_engine.domain.ctrl_state import CtrlIntent, CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.infrastructure.config_digest import configuration_digest
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from relay_engine.infrastructure.database_binding import verify_database_binding


@dataclass(frozen=True, slots=True)
class ReloadRequest:
    config_path: Path | None = None
    wait_seconds: float = 60

    def __post_init__(self) -> None:
        if not isfinite(self.wait_seconds) or self.wait_seconds <= 0:
            raise ValueConstraintError('reload wait must be positive finite seconds')


@dataclass(frozen=True, slots=True)
class ReloadResult:
    previous: LifecycleResult
    replacement: StartResult | None = None
    action: Literal['start', 'wait'] | None = None

    @property
    def ready(self) -> bool:
        return self.replacement is not None and self.replacement.ready

    @property
    def state(self) -> CtrlState | None:
        return self.previous.state if self.replacement is None else self.replacement.state


class ManagedReload:
    def __init__(self, files: CtrlFiles, processes: ProcessController | None = None) -> None:
        self.files = files
        self.processes = CtrlProcesses(files) if processes is None else processes
        self.diagnostics = ReloadDiagnostics()

    def _candidate(self, request: ReloadRequest, previous: LifecycleResult) -> CtrlIntent:
        if previous.state is None or previous.child is None or previous.child.readiness is None:
            raise CtrlError('binding', diagnostic=lifecycle_diagnostic(
                RecordDetail(code='record_binding_mismatch'), 'child_record'))
        old = self.files.read(CtrlIntent, launch_id=previous.state.launch_id)
        if old is None:
            raise CtrlError('record', diagnostic=lifecycle_diagnostic(
                RecordDetail(code='record_inconsistent'), 'intent_record'))
        self.processes.preflight()
        config = Path(old.config_path) if request.config_path is None else request.config_path
        candidate = prepare_start(self.files, config)
        if (candidate.database_path != old.database_path
                or candidate.database_parent != old.database_parent
                or candidate.database_identity != previous.child.readiness.database):
            raise CtrlError('binding', diagnostic=lifecycle_diagnostic(
                RecordDetail(code='record_binding_mismatch'), 'database', 'configuration'))
        return candidate

    @staticmethod
    def _verify(candidate: CtrlIntent) -> None:
        if configuration_digest(Path(candidate.config_path)) != candidate.config_digest:
            raise CtrlError('binding', diagnostic=lifecycle_diagnostic(
                RecordDetail(code='record_binding_mismatch'), 'config_file', 'configuration'))
        verify_database_binding(Path(candidate.database_path), intended_database(candidate))

    async def reload(self, request: ReloadRequest) -> ReloadResult:
        self.diagnostics = ReloadDiagnostics()
        try:
            return await self._reload(request)
        except (CtrlError, ProcessError, ConfigurationError, ValueConstraintError) as error:
            self.diagnostics.failure(error)
            raise

    async def _reload(self, request: ReloadRequest) -> ReloadResult:
        deadline = monotonic() + request.wait_seconds
        with self.files.lock() as lock:
            if isinstance(lock, CtrlBusy):
                raise CtrlError('lock')
            previous = await ManagedRecovery(self.files, self.processes).recover_locked(lock)
            if not previous.ready:
                return ReloadResult(self.diagnostics.lifecycle(previous), action=(
                    'start' if previous.state is None or previous.stopped else 'wait'
                ))
            if deadline - monotonic() <= 0:
                return ReloadResult(self.diagnostics.expired(previous, request.wait_seconds),
                                    action='wait')
            candidate = self._candidate(request, previous)
            if deadline - monotonic() <= 0:
                return ReloadResult(self.diagnostics.expired(previous, request.wait_seconds),
                                    action='wait')
            old_state = previous.state
            if old_state is None:
                raise CtrlError('binding')
            transaction = CtrlState(
                version=2, workspace=self.files.workspace, launch_id=old_state.launch_id,
                operation_id=candidate.operation_id, operation='reload', phase=previous.phase,
                previous_launch_id=old_state.launch_id, updated_at_ms=time_ns() // 1_000_000,
            )
            completed = False
            try:
                self.files.write(transaction, lock)
                self.diagnostics.effects = self.diagnostics.effects.model_copy(
                    update={'controller_state_written': True},
                )
                self._verify(candidate)
                remaining = deadline - monotonic()
                if remaining <= 0:
                    completed = True
                    return ReloadResult(self.diagnostics.expired(previous, request.wait_seconds),
                                        action='wait')
                self.diagnostics.stage = 'reload_stop'
                self.diagnostics.effects = self.diagnostics.effects.model_copy(
                    update={'stop_request_written': None, 'signal_sent': None},
                )
                previous = await ManagedStop(self.files, self.processes).stop_locked(
                    lock, wait_seconds=remaining,
                )
                self.diagnostics.stopped(previous)
                self.diagnostics.stage = (
                    'reload_after_stop' if previous.stopped else 'reload_stop'
                )
                self.diagnostics.effects = self.diagnostics.effects.model_copy(update={
                    'stop_request_written': self.files.read(
                        CtrlStopRequest, launch_id=old_state.launch_id,
                    ) is not None,
                })
                if not previous.stopped or deadline - monotonic() <= 0:
                    completed = True
                    return ReloadResult(
                        (self.diagnostics.expired(previous, request.wait_seconds)
                         if previous.stopped else self.diagnostics.lifecycle(previous)),
                        action='wait' if not previous.stopped else 'start',
                    )
                self._verify(candidate)
                if deadline - monotonic() <= 0:
                    completed = True
                    return ReloadResult(self.diagnostics.expired(previous, request.wait_seconds),
                                        action='start')
                self.diagnostics.replacing()
                starter = ManagedStart(self.files, self.processes)
                try:
                    replacement = await starter.start_prepared_locked(
                        lock, candidate, deadline=deadline, previous_launch_id=old_state.launch_id,
                    )
                finally:
                    self.diagnostics.spawned(starter.effects)
                completed = True
                return ReloadResult(self.diagnostics.lifecycle(previous),
                                    self.diagnostics.replacement(replacement), action=(
                    None if replacement.ready else
                    'start' if replacement.exit is not None else 'wait'
                ))
            finally:
                if not completed:
                    primary = sys.exception()
                    try:
                        self._interrupt(lock)
                    finally:
                        if primary is not None:
                            raise primary

    def _interrupt(self, lock: CtrlLock) -> None:
        primary = sys.exception()
        with LockedLifecycle(self.files, self.processes, lock) as lifecycle:
            try:
                current = lifecycle.state
                match self.diagnostics.stage:
                    case 'reload_stop':
                        self.diagnostics.effects = self.diagnostics.effects.model_copy(update={
                            'stop_request_written': lifecycle.stop_request is not None,
                        })
                    case 'reload_before_stop' | 'reload_after_stop' | 'reload_replacement':
                        pass
                    case unreachable:
                        assert_never(unreachable)
                if current is not None and current.phase not in ('exited', 'interrupted'):
                    lifecycle.phase('interrupted')
            finally:
                if primary is not None:
                    raise primary
