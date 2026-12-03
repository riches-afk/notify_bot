import asyncio
import sys
from dataclasses import replace
from math import isfinite
from time import time_ns
from uuid import uuid4

from relay_engine.application.ctrl_lifecycle import LifecycleResult, LockedLifecycle
from relay_engine.application.ctrl_lifecycle_diagnostics import (
    lifecycle_diagnostic,
    observation_deadline,
    retain_failure,
    with_effects,
)
from relay_engine.contracts.ctrl_process import ProcessController, ProcessError
from relay_engine.domain.ctrl_diagnostics import ObservationDetail, ObservedEffects
from relay_engine.domain.ctrl_state import CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_process import CtrlProcesses


def _budget(wait_seconds: float) -> None:
    if not isfinite(wait_seconds) or wait_seconds <= 0:
        raise ValueConstraintError('controller wait must be positive finite seconds')


class ManagedStop:
    def __init__(self, files: CtrlFiles, processes: ProcessController | None = None) -> None:
        self.files = files
        self.processes = CtrlProcesses(files) if processes is None else processes

    async def stop(self, *, wait_seconds: float = 60) -> LifecycleResult:
        _budget(wait_seconds)
        with self.files.lock() as lock:
            if isinstance(lock, CtrlBusy):
                raise CtrlError('lock')
            written = ObservedEffects()
            with LockedLifecycle(self.files, self.processes, lock) as lifecycle:
                lifecycle.released()
                current = lifecycle.state
                if current is not None and current.phase != 'exited':
                    self.files.write(CtrlState(
                        version=2, workspace=current.workspace, launch_id=current.launch_id,
                        operation_id=uuid4().hex, operation='stop', phase=current.phase,
                        updated_at_ms=time_ns() // 1_000_000,
                        previous_launch_id=current.previous_launch_id,
                        interrupted_from=current.interrupted_from,
                    ), lock)
                    written = ObservedEffects(controller_state_written=True)
            try:
                result = await self.stop_locked(lock, wait_seconds=wait_seconds)
            except (CtrlError, ProcessError) as error:
                retain_failure(error, with_effects(lifecycle_diagnostic(
                    ObservationDetail(code='observation_unavailable'), 'process', 'stop'), written))
                raise
            return replace(result, diagnostic=(None if result.diagnostic is None else
                                               with_effects(result.diagnostic, written)))

    async def wait(self, *, wait_seconds: float = 60) -> LifecycleResult:
        _budget(wait_seconds)
        with self.files.lock() as lock:
            if isinstance(lock, CtrlBusy):
                raise CtrlError('lock')
            return await self.wait_locked(lock, wait_seconds=wait_seconds)

    async def stop_locked(self, lock: CtrlLock, *, wait_seconds: float = 60) -> LifecycleResult:
        """Keep the caller's controller lock and operation ID throughout stop and physical wait."""
        return await self._run_locked(lock, wait_seconds, request_stop=True)

    async def wait_locked(self, lock: CtrlLock, *, wait_seconds: float = 60) -> LifecycleResult:
        return await self._run_locked(lock, wait_seconds, request_stop=False)

    async def _run_locked(
        self, lock: CtrlLock, wait_seconds: float, *, request_stop: bool,
    ) -> LifecycleResult:
        _budget(wait_seconds)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_seconds
        with LockedLifecycle(self.files, self.processes, lock) as lifecycle:
            lifecycle.released()
            completed = False
            try:
                result = await lifecycle.observe(readiness=not request_stop)
                if request_stop and lifecycle.state is not None and not result.stopped:
                    if lifecycle.stop_request is None:
                        self.files.write(CtrlStopRequest(
                            version=2, workspace=self.files.workspace,
                            launch_id=lifecycle.state.launch_id,
                            operation_id=lifecycle.state.operation_id,
                            requested_at_ms=time_ns() // 1_000_000,
                        ), lock)
                    lifecycle.phase('stopping')
                signaled = False
                while True:
                    result = await lifecycle.observe(readiness=not request_stop)
                    if request_stop and lifecycle.handle is not None and not signaled:
                        lifecycle.effects = lifecycle.effects.model_copy(
                            update={'signal_sent': None},
                        )
                        sent = lifecycle.handle.terminate()
                        lifecycle.effects = lifecycle.effects.model_copy(
                            update={'signal_sent': sent},
                        )
                        signaled = True
                    if result.stopped or result.ready:
                        result = replace(result, state=lifecycle.phase(result.phase),
                                         diagnostic=(None if result.diagnostic is None else
                                             with_effects(result.diagnostic, lifecycle.effects)))
                        completed = True
                        return result
                    if result.phase == 'unknown' and lifecycle.child is not None:
                        result = replace(result, state=lifecycle.phase('unknown'),
                                         diagnostic=(None if result.diagnostic is None else
                                             with_effects(result.diagnostic, lifecycle.effects)))
                        completed = True
                        return result
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        completed = True
                        diagnostic = observation_deadline(result.diagnostic, result.phase,
                                                          wait_seconds)
                        return replace(result, state=lifecycle.state,
                                       diagnostic=with_effects(diagnostic, lifecycle.effects))
                    await asyncio.sleep(min(remaining, 0.05))
            finally:
                if not completed:
                    primary = sys.exception()
                    retain_failure(primary, with_effects(lifecycle_diagnostic(
                        ObservationDetail(code='observation_unavailable'), 'process', 'stop'),
                        lifecycle.effects))
                    try:
                        lifecycle.phase('interrupted')
                    finally:
                        if primary is not None:
                            raise primary
