from dataclasses import replace

from relay_engine.application.ctrl_lifecycle import LifecycleResult, LockedLifecycle
from relay_engine.application.ctrl_lifecycle_diagnostics import (
    lifecycle_diagnostic,
    retain_failure,
    with_effects,
)
from relay_engine.contracts.ctrl_process import ProcessController, ProcessError
from relay_engine.domain.ctrl_diagnostics import ObservationDetail
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_process import CtrlProcesses


class ManagedRecovery:
    def __init__(self, files: CtrlFiles, processes: ProcessController | None = None) -> None:
        self.files = files
        self.processes = CtrlProcesses(files) if processes is None else processes

    async def status(self) -> LifecycleResult:
        with self.files.lock() as lock:
            if isinstance(lock, CtrlBusy):
                raise CtrlError('lock')
            with LockedLifecycle(self.files, self.processes, lock) as lifecycle:
                try:
                    return await lifecycle.observe()
                except (CtrlError, ProcessError) as error:
                    retain_failure(error, with_effects(lifecycle_diagnostic(
                        ObservationDetail(code='observation_unavailable'),
                        'observation', 'recovery'),
                        lifecycle.effects))
                    raise

    async def recover(self) -> LifecycleResult:
        with self.files.lock() as lock:
            if isinstance(lock, CtrlBusy):
                raise CtrlError('lock')
            return await self.recover_locked(lock)

    async def recover_locked(self, lock: CtrlLock) -> LifecycleResult:
        """Reconcile evidence only; preserve the recorded transaction without replaying it."""
        with LockedLifecycle(self.files, self.processes, lock) as lifecycle:
            try:
                result = await lifecycle.observe()
                return replace(result, state=lifecycle.phase(result.phase),
                               diagnostic=(None if result.diagnostic is None else
                                           with_effects(result.diagnostic, lifecycle.effects)))
            except (CtrlError, ProcessError) as error:
                retain_failure(error, with_effects(lifecycle_diagnostic(
                    ObservationDetail(code='observation_unavailable'), 'observation', 'recovery'),
                    lifecycle.effects))
                raise
