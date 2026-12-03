import asyncio
import os
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_start import StartRequest
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.contracts.ctrl_process import ProcessExit
from relay_engine.domain.ctrl_state import CtrlSettings, CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import VerifiedProcess
from tests.application.ctrl_gated_fixture import gated_start
from tests.application.ctrl_start_fixture import minimal_config, prepared_launch
from tests.application.ctrl_stop_fixture import FalsyCancellation, ready_gate, release_during_wait


def test_preserves_finalizer_when_stop_times_out_and_is_repeated(tmp_path: Path) -> None:
    # Given a real managed Runtime and interpreter finalizer, with changed current inputs.
    before = set(Path('/proc/self/fd').iterdir())
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        launch = gate.result.state.launch_id
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            files.write(CtrlSettings(
                version=2, workspace=files.workspace,
                selected_config=str(tmp_path / 'runtime/other.yaml'),
            ), lock)
        gate.request.config_path.unlink()
        original = VerifiedProcess.terminate

        def terminate(handle: VerifiedProcess) -> bool:
            assert files.read(CtrlStopRequest, launch_id=launch) is not None
            with files.lock() as busy:
                assert busy == CtrlBusy('controller')
            return original(handle)

        # When the first stop budget expires and a second stop reaches the finalizer.
        with (patch.object(VerifiedProcess, 'terminate', terminate),
              patch('relay_engine.application.ctrl_lifecycle.observe_matching_runtime',
                    side_effect=AssertionError('stop read database readiness'))):
            first = asyncio.run(ManagedStop(files).stop(wait_seconds=0.1))
            assert gate.channel.recv(1) == b'F'
            output = (tmp_path / 'runtime/notify_bot_ctrl/launches' / launch / 'output.log')
            output.write_text('stopped; exit_code=0; owner released; ready\n')
            saved = files.read(CtrlStopRequest, launch_id=launch)
            second = asyncio.run(ManagedStop(files).stop(wait_seconds=0.01))
        # Then Runtime cleanup and repeated SIGTERM have not ended physical lifetime.
        assert not first.stopped and not second.stopped
        assert second.phase == 'stopping' and second.exit is None
        assert second.diagnostic is not None
        assert second.diagnostic.code == 'observation_deadline'
        assert second.diagnostic.effects.reservation_released is False
        assert second.diagnostic.effects.signal_sent is True
        assert second.diagnostic.effects.controller_state_written is True
        assert files.read(CtrlStopRequest, launch_id=launch) == saved
        gate.channel.sendall(b'Q')
        assert gate.channel.recv(1) == b'A'
        assert gate.child.wait(0) is None
        with files.lock('reservation', launch_id=launch) as held:
            assert held == CtrlBusy('reservation')
        finished = asyncio.run(release_during_wait(ManagedStop(files), gate))
        assert finished.stopped and finished.reservation_released
        assert finished.exit == ProcessExit(None)
        assert gate.child.wait(15) == ProcessExit(0)
        assert files.read(CtrlState) == finished.state
    assert set(Path('/proc/self/fd').iterdir()) == before


def test_records_only_request_when_child_has_not_registered(tmp_path: Path) -> None:
    # Given a real reserved child stopped before registration.
    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path), wait_seconds=0.01)
        with gated_start(files, request) as gate:
            stopper = ManagedStop(files, gate.starter.processes)
            # When stop times out before registration, no signal capability may be used.
            with patch('signal.pidfd_send_signal', side_effect=AssertionError('early signal')):
                pending = asyncio.run(stopper.stop(wait_seconds=0.01))
            # Then durable stop is consumed on later registration without Runtime work.
            assert pending.phase == 'stopping' and not pending.stopped
            assert pending.state is not None
            saved = files.read(CtrlStopRequest, launch_id=pending.state.launch_id)
            assert saved is not None
            gate.channel.sendall(b'R')
            assert gate.channel.recv(1) == b'F'
            complete = asyncio.run(release_during_wait(stopper, gate))
            assert complete.stopped
            assert not (tmp_path / 'runtime/inbox.db').exists()
            assert files.read(CtrlStopRequest, launch_id=pending.state.launch_id) == saved


def test_observes_later_ready_child_when_wait_started_before_registration(tmp_path: Path) -> None:
    # Given a pending real child and a waiting controller which must never signal it.
    with (open_ctrl_files(tmp_path, create=True) as files,
          gated_start(files, StartRequest(minimal_config(tmp_path), wait_seconds=0.01)) as gate):
        async def scenario() -> None:
            waiter = ManagedStop(files, gate.starter.processes)
            task = asyncio.create_task(waiter.wait(wait_seconds=15))
            await asyncio.sleep(0)
            gate.channel.sendall(b'R')
            result = await task
            assert result.ready and result.phase == 'running'
            assert not result.stopped and gate.child.wait(0) is None
        # When registration arrives during observation; Then wait resolves exact readiness.
        with patch('signal.pidfd_send_signal', side_effect=AssertionError('wait signaled')):
            asyncio.run(scenario())


@pytest.mark.parametrize('wait', [0, -1, float('nan'), float('inf')])
def test_rejects_invalid_budget_when_stop_or_wait_is_requested(tmp_path: Path, wait: float) -> None:
    # Given no active launch; When either public API receives invalid input.
    with open_ctrl_files(tmp_path, create=True) as files:
        for operation in (ManagedStop(files).stop, ManagedStop(files).wait):
            with pytest.raises(ValueConstraintError):
                asyncio.run(operation(wait_seconds=wait))
        # Then validation precedes record publication.
        assert files.read(CtrlState) is None


def test_holds_one_lock_when_reload_reuses_locked_stop(tmp_path: Path) -> None:
    # Given a free unregistered reservation and an existing reload transaction.
    with open_ctrl_files(tmp_path, create=True) as files:
        prepared_launch(files)
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            state = files.read(CtrlState)
            assert state is not None
            state = state.model_copy(update={'operation': 'reload', 'operation_id': 'reload-1'})
            files.write(state, lock)
            # When T5 invokes stop with its existing lock, no reentrant flock is allowed.
            result = asyncio.run(ManagedStop(files).stop_locked(lock, wait_seconds=1))
            # Then settled state retains transaction identity and the caller still owns its lock.
            assert result.stopped and result.state is not None
            assert result.state.operation == 'reload'
            assert result.state.operation_id == 'reload-1'
            with files.lock() as busy:
                assert busy == CtrlBusy('controller')


@pytest.mark.parametrize('secondary', [False, True])
def test_preserves_first_cancellation_when_wait_is_repeatedly_interrupted(
    tmp_path: Path, secondary: bool,
) -> None:
    # Given a held pending launch and a falsy first cancellation.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        failure = FalsyCancellation()
        original = CtrlFiles.write

        def write(store: CtrlFiles, record: CtrlState | CtrlStopRequest, lock: CtrlLock) -> None:
            original(store, record, lock)
            if isinstance(record, CtrlState) and record.phase == 'interrupted' and secondary:
                raise asyncio.CancelledError('second cancellation')

        async def cancel(delay: float) -> None:
            raise failure

        # When cancellation interrupts observation and optionally its persistence unwind.
        with (files.lock('reservation', launch_id=intent.launch_id),
              patch('relay_engine.application.ctrl_stop.asyncio.sleep', cancel),
              patch.object(CtrlFiles, 'write', write),
              pytest.raises(asyncio.CancelledError) as raised):
            asyncio.run(ManagedStop(files).wait(wait_seconds=1))
        # Then only observation ends and the original exception/phase survive.
        assert raised.value is failure
        state = files.read(CtrlState)
        assert state is not None
        assert (state.phase, state.interrupted_from) == ('interrupted', 'registering')
        assert files.read(CtrlStopRequest, launch_id=intent.launch_id) is None
        with (files.lock('reservation', launch_id=intent.launch_id),
              patch('relay_engine.application.ctrl_stop.asyncio.sleep', cancel),
              pytest.raises(asyncio.CancelledError) as repeated):
            asyncio.run(ManagedStop(files).wait(wait_seconds=1))
        assert repeated.value is failure
        again = files.read(CtrlState)
        assert again is not None and again.interrupted_from == 'registering'


def test_refuses_mutation_when_controller_lock_is_busy(tmp_path: Path) -> None:
    # Given another console owns the stable lock.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock():
        # When stop competes; Then it fails without creating state or a stop request.
        with pytest.raises(CtrlError) as raised:
            asyncio.run(ManagedStop(files).stop(wait_seconds=1))
        assert raised.value.category == 'lock'
        assert files.read(CtrlState) is None


def test_retains_owned_exit_status_when_controller_keeps_process_adapter(tmp_path: Path) -> None:
    # Given the original controller retains wait ownership across shutdown.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        stopper = ManagedStop(files, gate.starter.processes)
        pending = asyncio.run(stopper.stop(wait_seconds=0.01))
        assert not pending.stopped
        assert gate.channel.recv(1) == b'F'
        # When the same operation observes actual exit; Then it reaps the child exactly once.
        result = asyncio.run(release_during_wait(stopper, gate))
        assert result.stopped and result.exit == ProcessExit(0)
        with pytest.raises(ChildProcessError):
            os.waitpid(gate.child.pid, os.WNOHANG)


def test_requires_reservation_release_when_pidfd_already_proves_exit(tmp_path: Path) -> None:
    # Given a real stopped child and a separate holder of its stable reservation inode.
    with (open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate,
          ExitStack() as held):
        stopper = ManagedStop(files, gate.starter.processes)
        asyncio.run(stopper.stop(wait_seconds=0.01))
        assert gate.channel.recv(1) == b'F'
        original = VerifiedProcess.wait
        reserved = False

        def wait(handle: VerifiedProcess, seconds: float) -> ProcessExit | None:
            nonlocal reserved
            result = original(handle, seconds)
            if result is not None and not reserved:
                lock = held.enter_context(files.lock(
                    'reservation', launch_id=gate.result.state.launch_id,
                ))
                assert isinstance(lock, CtrlLock)
                reserved = True
            return result

        async def observe() -> None:
            asyncio.get_running_loop().call_soon(gate.channel.sendall, b'X')
            result = await stopper.wait(wait_seconds=0.2)
            assert result.exit == ProcessExit(0)
            assert not result.stopped and not result.reservation_released
            assert result.diagnostic is not None
            assert result.diagnostic.resource.kind == 'reservation'
            assert result.diagnostic.effects.physical_exit is True
            assert result.diagnostic.effects.reservation_released is False

        # When pidfd reports exit while reservation remains held; Then shutdown stays pending.
        with patch.object(VerifiedProcess, 'wait', wait):
            asyncio.run(observe())


def test_observes_absence_when_unregistered_reservation_is_released(tmp_path: Path) -> None:
    # Given a still-held registration gap which later closes without creating a child.
    with open_ctrl_files(tmp_path, create=True) as files, ExitStack() as held:
        intent = prepared_launch(files)
        held.enter_context(files.lock('reservation', launch_id=intent.launch_id))

        async def observe() -> None:
            asyncio.get_running_loop().call_soon(held.close)
            result = await ManagedStop(files).wait(wait_seconds=1)
            assert result.stopped and result.exit == ProcessExit(None)
            assert result.child is None

        # When wait sees the verified release; Then no pending entry remains possible.
        asyncio.run(observe())
