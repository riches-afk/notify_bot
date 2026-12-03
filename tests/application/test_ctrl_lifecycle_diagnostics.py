import errno
import os
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import anyio
import pytest

from relay_engine.application.ctrl_lifecycle import LifecycleResult
from relay_engine.application.ctrl_recovery import ManagedRecovery
from relay_engine.application.ctrl_start import ManagedStart, StartRequest, StartResult
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    ObservedEffects,
    ProcessDetail,
    RecordDetail,
)
from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.domain.ctrl_values import CtrlError, CtrlPhase
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses, VerifiedProcess
from tests.application.ctrl_gated_fixture import gated_start
from tests.application.ctrl_start_fixture import minimal_config, prepared_launch
from tests.application.ctrl_stop_fixture import ready_gate


@pytest.mark.parametrize('operation', ['start', 'status', 'recover', 'stop', 'wait'])
def test_explains_registration_gap_when_reservation_is_held(
    tmp_path: Path, operation: Literal['start', 'status', 'recover', 'stop', 'wait'],
) -> None:
    # Given a real reservation protecting an entry which has not registered.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        with files.lock('reservation', launch_id=intent.launch_id):
            # When the public lifecycle operation inspects it without a PID to signal.
            result: StartResult | LifecycleResult
            match operation:
                case 'start':
                    result = anyio.run(ManagedStart(files).start,
                                       StartRequest(Path(intent.config_path), 0.001))
                case 'status':
                    result = anyio.run(ManagedRecovery(files).status)
                case 'recover':
                    result = anyio.run(ManagedRecovery(files).recover)
                case 'stop':
                    result = anyio.run(partial(ManagedStop(files).stop, wait_seconds=0.001))
                case 'wait':
                    result = anyio.run(partial(ManagedStop(files).wait, wait_seconds=0.001))
                case unreachable:
                    assert_never(unreachable)
        # Then the first specific diagnosis retains held-reservation uncertainty.
        assert not result.ready and result.exit is None
        assert result.diagnostic is not None
        assert result.diagnostic.code == 'process_registration_missing'
        assert result.diagnostic.effects.reservation_released is False
        assert result.diagnostic.effects.signal_sent is False
        assert result.diagnostic.effects.physical_exit is None


class FalsyPublicationError(CtrlError):
    def __bool__(self) -> bool:
        return False


def test_attaches_spawn_effect_when_first_publication_error_survives_cleanup(
    tmp_path: Path,
) -> None:
    # Given an existing specific publication diagnosis and a real child spawn.
    original = CtrlDiagnostic(
        stage='controller', operation='write', resource=DiagnosticResource(kind='state_record'),
        detail=RecordDetail(code='record_publication_failed'),
        effects=ObservedEffects(history_written=False),
    )
    failure = FalsyPublicationError('publication', diagnostic=original)
    phase = ManagedStart._phase

    def publish(
        starter: ManagedStart, state: CtrlState, next_phase: CtrlPhase, lock: CtrlLock,
    ) -> CtrlState:
        if next_phase == 'starting':
            raise failure
        return phase(starter, state, next_phase, lock)

    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path), 0.001)
        # When post-spawn phase publication fails and interruption persistence also fails.
        with (patch.object(ManagedStart, '_phase', publish),
              patch.object(ManagedStart, '_interrupt', side_effect=KeyboardInterrupt),
              pytest.raises(CtrlError) as raised, gated_start(files, request)):
            pytest.fail('publication failure was lost')
        # Then the original falsy exception and specific diagnosis retain observed side effects.
        assert raised.value is failure
        assert failure.diagnostic is not None
        assert failure.diagnostic.detail == original.detail
        assert failure.diagnostic.stage == original.stage
        assert failure.diagnostic.effects.child_spawned is True
        assert failure.diagnostic.effects.controller_state_written is True
        assert failure.diagnostic.effects.history_written is False


def test_attaches_stop_effect_when_specific_signal_failure_propagates(tmp_path: Path) -> None:
    # Given a live child and a process-adapter diagnosis with a known negative signal fact.
    original = CtrlDiagnostic(
        stage='stop', operation='signal', resource=DiagnosticResource(kind='process'),
        detail=ProcessDetail(code='process_signal_failed'),
        effects=ObservedEffects(signal_sent=False),
    )
    failure = ProcessError('signal', diagnostic=original)
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        # When the real stop owner persists its request before the signal boundary fails.
        with (patch.object(VerifiedProcess, 'terminate', side_effect=failure),
              pytest.raises(ProcessError) as raised):
            anyio.run(partial(ManagedStop(files).stop, wait_seconds=0.001))
        # Then it propagates that same error without replacing the specific signal diagnosis.
        assert raised.value is failure and gate.child.wait(0) is None
        assert failure.diagnostic is not None
        assert failure.diagnostic.detail == original.detail
        assert failure.diagnostic.effects.signal_sent is False
        assert failure.diagnostic.effects.controller_state_written is True


@pytest.mark.parametrize('operation', ['status', 'recover'])
def test_preserves_wait_fault_when_recovery_observation_fails(
    tmp_path: Path, operation: Literal['status', 'recover'],
) -> None:
    # Given a real verified child handle and a fault at its kernel-wait boundary.
    failure = ProcessError('wait')
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files):
        recovery = ManagedRecovery(files)
        commands = {'status': recovery.status, 'recover': recovery.recover}
        # When observation fails; Then the original fault gains only known observation effects.
        with (patch.object(VerifiedProcess, 'wait', side_effect=failure),
              pytest.raises(ProcessError) as raised):
            anyio.run(commands[operation])
        assert raised.value is failure
        assert failure.diagnostic is not None
        assert failure.diagnostic.code == 'process_wait_failed'
        assert failure.diagnostic.effects.signal_sent is False
        assert failure.diagnostic.effects.child_spawned is False


@pytest.mark.parametrize('operation', ['status', 'recover', 'wait'])
@pytest.mark.parametrize('failure', [StorageError('io'), RuntimeError('private plugin fault')])
def test_preserves_first_fault_when_retained_handle_close_also_fails(
    tmp_path: Path,
    operation: Literal['status', 'recover', 'wait'],
    failure: StorageError | RuntimeError,
) -> None:
    # Given a real retained pidfd, a probe fault and a second OS fault after physically closing it.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files):
        opened, close = CtrlProcesses.open, os.close
        descriptors: list[int] = []

        @contextmanager
        def observe(processes: CtrlProcesses, launch_id: str) -> Iterator[VerifiedProcess]:
            with opened(processes, launch_id) as handle:
                descriptors.append(handle._descriptor)
                yield handle

        def close_descriptor(descriptor: int) -> None:
            close(descriptor)
            if descriptor in descriptors:
                descriptors.remove(descriptor)
                raise OSError(errno.EIO, 'private secondary close fault')

        recovery, stopper = ManagedRecovery(files), ManagedStop(files)
        commands: dict[str, Callable[[], Awaitable[LifecycleResult]]] = {
            'status': recovery.status, 'recover': recovery.recover,
                    'wait': partial(stopper.wait, wait_seconds=0.001)}
        # When the real public operation unwinds through the retained handle's physical close.
        with (patch.object(CtrlProcesses, 'open', observe), patch('os.close', close_descriptor),
              patch('relay_engine.infrastructure.sqlite_operations._SqliteOperationsReader.probe',
                    side_effect=failure), pytest.raises(type(failure)) as raised):
            anyio.run(commands[operation])
        # Then teardown is drained and the original storage/plugin fault keeps its identity.
        assert raised.value is failure
        assert descriptors == []
