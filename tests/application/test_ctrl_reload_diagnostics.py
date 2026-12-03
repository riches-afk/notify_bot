import errno
import os
from pathlib import Path
from unittest.mock import patch

import anyio
import pytest

from relay_engine.application.ctrl_lifecycle import LockedLifecycle
from relay_engine.application.ctrl_reload import ManagedReload, ReloadRequest
from relay_engine.application.ctrl_start import ManagedStart
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    ObservedEffects,
    ProcessDetail,
    RecordDetail,
)
from relay_engine.domain.ctrl_state import ControllerRecord, CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlError, CtrlPhase
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import VerifiedProcess
from tests.application.ctrl_reload_fixture import running
from tests.application.ctrl_stop_fixture import ready_gate


class FalsyReloadError(CtrlError):
    def __bool__(self) -> bool:
        return False


@pytest.mark.parametrize('replaced', [False, True])
def test_distinguishes_stop_publication_when_reload_request_write_fails(
    tmp_path: Path, replaced: bool,
) -> None:
    # Given a failure on either side of the real stop-record replacement boundary.
    failure = FalsyReloadError('publication', diagnostic=CtrlDiagnostic(
        stage='stop', operation='fsync', resource=DiagnosticResource(kind='stop_record'),
        detail=RecordDetail(code='record_publication_failed'), os_cause='no_space',
        effects=ObservedEffects(record_replaced=replaced, durability_confirmed=False),
    ))
    write = CtrlFiles.write

    def publish(files: CtrlFiles, record: ControllerRecord, lock: CtrlLock) -> None:
        if isinstance(record, CtrlStopRequest):
            if replaced:
                write(files, record, lock)
            raise failure
        write(files, record, lock)

    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        # When the first stop request fails before any signal is attempted.
        with (patch.object(CtrlFiles, 'write', publish), pytest.raises(CtrlError) as raised):
            anyio.run(ManagedReload(files, gate.starter.processes).reload, ReloadRequest())
        # Then separate persisted stop evidence from signal, exit and replacement effects.
        assert raised.value is failure and gate.child.wait(0) is None
        diagnostic = failure.diagnostic
        assert diagnostic is not None and diagnostic.stage == 'reload_stop'
        assert diagnostic.effects.stop_request_written is replaced
        assert diagnostic.effects.durability_confirmed is False
        assert diagnostic.effects.signal_sent is False
        assert diagnostic.effects.previous_stopped is None
        assert diagnostic.effects.replacement_started is False


def test_retains_signal_cause_when_stop_syscall_outcome_is_uncertain(tmp_path: Path) -> None:
    # Given the real stop request writer and a leaf signal fault without a confirmed syscall result.
    original = CtrlDiagnostic(
        stage='stop', operation='signal', resource=DiagnosticResource(kind='process'),
        detail=ProcessDetail(code='process_signal_failed'), os_cause='io_error',
    )
    failure = ProcessError('signal', diagnostic=original)
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        # When reload reaches the retained handle's stop boundary.
        with (patch.object(VerifiedProcess, 'terminate', side_effect=failure),
              pytest.raises(ProcessError) as raised):
            anyio.run(ManagedReload(files, gate.starter.processes).reload, ReloadRequest())
        # Then the first error and cause survive without inventing signal or physical exit success.
        assert raised.value is failure
        diagnostic = failure.diagnostic
        assert diagnostic is not None and diagnostic.stage == 'reload_stop'
        assert diagnostic.detail == original.detail and diagnostic.os_cause == 'io_error'
        assert diagnostic.effects.stop_request_written is True
        assert diagnostic.effects.signal_sent is None
        assert diagnostic.effects.previous_stopped is None
        assert diagnostic.effects.replacement_started is False


def test_retains_spawn_uncertainty_when_old_process_has_physically_stopped(tmp_path: Path) -> None:
    # Given a known leaf spawn fault whose syscall result cannot prove child creation.
    failure = ProcessError('spawn', diagnostic=CtrlDiagnostic(
        stage='spawn', operation='spawn', resource=DiagnosticResource(kind='process'),
        detail=ProcessDetail(code='process_spawn_failed'), os_cause='io_error',
    ))
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, _):
        # When the replacement spawn fails after confirmed old exit and reservation release.
        with (patch.object(processes, 'spawn', side_effect=failure),
              pytest.raises(ProcessError) as raised):
            anyio.run(ManagedReload(files, processes).reload, ReloadRequest())
        # Then distinguish confirmed old stop from unknown replacement spawn, retaining the cause.
        assert raised.value is failure
        diagnostic = failure.diagnostic
        assert diagnostic is not None and diagnostic.stage == 'reload_replacement'
        assert diagnostic.code == 'process_spawn_failed' and diagnostic.os_cause == 'io_error'
        assert diagnostic.effects.previous_stopped is True
        assert diagnostic.effects.stop_request_written is True
        assert diagnostic.effects.signal_sent is True
        assert diagnostic.effects.child_spawned is None
        assert diagnostic.effects.replacement_started is None


def test_retains_first_publication_failure_when_replacement_has_spawned(tmp_path: Path) -> None:
    # Given a falsy publication failure after a real replacement spawn and failing cleanup.
    original = CtrlDiagnostic(
        stage='controller', operation='fsync', resource=DiagnosticResource(kind='state_record'),
        detail=RecordDetail(code='record_publication_failed'), os_cause='no_space',
        effects=ObservedEffects(record_replaced=True, durability_confirmed=False),
    )
    failure = FalsyReloadError('publication', diagnostic=original)
    phase = ManagedStart._phase

    def publish(
        starter: ManagedStart, state: CtrlState, next_phase: CtrlPhase, lock: CtrlLock,
    ) -> CtrlState:
        if next_phase == 'starting' and state.previous_launch_id is not None:
            raise failure
        return phase(starter, state, next_phase, lock)

    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, _):
        # When replacement publication fails, including a secondary reload interruption fault.
        with (patch.object(ManagedStart, '_phase', publish),
              patch.object(ManagedReload, '_interrupt', side_effect=KeyboardInterrupt),
              pytest.raises(CtrlError) as raised):
            anyio.run(ManagedReload(files, processes).reload, ReloadRequest())
        # Then the first exception keeps identity, leaf details and independently observed effects.
        assert raised.value is failure
        diagnostic = failure.diagnostic
        assert diagnostic is not None and diagnostic.stage == 'reload_replacement'
        assert diagnostic.detail == original.detail and diagnostic.os_cause == 'no_space'
        assert diagnostic.effects.previous_stopped is True
        assert diagnostic.effects.replacement_started is True
        assert diagnostic.effects.stop_request_written is True
        assert diagnostic.effects.record_replaced is True
        assert diagnostic.effects.durability_confirmed is False


@pytest.mark.parametrize('failure', [
    StorageError('io'), RuntimeError('private plugin fault'), None,
])
def test_passes_primary_fault_to_cleanup_when_reload_interruption_closes_a_handle(
    tmp_path: Path, failure: StorageError | RuntimeError | None,
) -> None:
    # Given a real pidfd acquired during interruption and a physical close which also fails.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        close = os.close
        descriptors: list[int] = []

        def interrupt(lifecycle: LockedLifecycle, phase: CtrlPhase) -> CtrlState | None:
            handle = lifecycle.handles.enter_context(gate.starter.processes.open(
                gate.result.state.launch_id,
            ))
            assert isinstance(handle, VerifiedProcess)
            descriptors.append(handle._descriptor)
            if failure is not None:
                raise failure
            return lifecycle.state

        def close_descriptor(descriptor: int) -> None:
            close(descriptor)
            if descriptor in descriptors:
                descriptors.remove(descriptor)
                raise OSError(errno.EIO, 'private secondary close fault')

        # When the interruption path unwinds through LockedLifecycle.
        with (files.lock() as lock, patch.object(LockedLifecycle, 'phase', interrupt),
              patch('os.close', close_descriptor),
              pytest.raises(ProcessError if failure is None else type(failure)) as raised):
            assert isinstance(lock, CtrlLock)
            ManagedReload(files, gate.starter.processes)._interrupt(lock)
        # Then a primary failure wins; a close-only fault still propagates instead of being hidden.
        if failure is not None:
            assert raised.value is failure
        else:
            assert isinstance(raised.value, ProcessError)
            assert raised.value.diagnostic is not None
            assert raised.value.diagnostic.operation == 'close'
        assert descriptors == []
