import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_recovery import ManagedRecovery
from relay_engine.application.ctrl_reload import ManagedReload, ReloadRequest
from relay_engine.application.ctrl_start import ManagedStart, StartResult
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.domain.ctrl_state import CtrlIntent, CtrlState
from relay_engine.domain.ctrl_values import CtrlPhase
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import VerifiedProcess
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.application.ctrl_reload_fixture import launches, running
from tests.application.ctrl_start_fixture import prepared_launch
from tests.application.ctrl_stop_fixture import FalsyCancellation, ready_gate, release_during_wait


def test_keeps_failed_replacement_when_external_engine_owner_wins_race(tmp_path: Path) -> None:
    # Given an external engine owner acquires the old DB after physical exit, before fresh startup.
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, old):
        start = ManagedStart.start_prepared_locked

        async def race(
            starter: ManagedStart, lock: CtrlLock, intent: CtrlIntent, *, deadline: float,
            previous_launch_id: str,
        ) -> StartResult:
            async with open_runtime_owner(Path(intent.database_path)):
                return await start(starter, lock, intent, deadline=deadline,
                                   previous_launch_id=previous_launch_id)

        # When the normal replacement child fails the real engine ownership guard.
        with patch.object(ManagedStart, 'start_prepared_locked', race):
            result = asyncio.run(ManagedReload(files, processes).reload(ReloadRequest()))
        # Then no old configuration is restarted and recovery does not retry the failed launch.
        assert not result.ready and result.action == 'start'
        assert result.previous.stopped and result.replacement is not None
        assert result.replacement.exit is not None
        assert result.replacement.exit.exit_code == 1
        assert result.state is not None and result.state.phase == 'exited'
        assert launches(files) == {old.state.launch_id, result.state.launch_id}
        with patch.object(processes, 'spawn', side_effect=AssertionError('rollback')):
            recovered = asyncio.run(ManagedRecovery(files, processes).recover())
        assert recovered.stopped and recovered.state == result.state


def test_keeps_shutdown_pending_when_reload_is_interrupted_after_stop_request(
    tmp_path: Path,
) -> None:
    # Given a managed child with a controlled finalizer and a falsy controller cancellation.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        terminate = VerifiedProcess.terminate
        failure = FalsyCancellation()

        def interrupt(handle: VerifiedProcess) -> bool:
            terminate(handle)
            raise failure

        # When reload is interrupted just after verified graceful stop entry.
        with (patch.object(VerifiedProcess, 'terminate', interrupt),
              pytest.raises(asyncio.CancelledError) as raised):
            asyncio.run(ManagedReload(files, gate.starter.processes).reload(ReloadRequest()))
        # Then reopen/recover observes the old stopping child without completing reload.
        assert raised.value is failure
        assert gate.channel.recv(1) == b'F'
        state = files.read(CtrlState)
        assert state is not None and state.phase == 'interrupted'
        assert state.interrupted_from == 'stopping' and state.operation == 'reload'
        with (open_ctrl_files(tmp_path) as reopened,
              patch('relay_engine.infrastructure.ctrl_process.CtrlProcesses.spawn',
                    side_effect=AssertionError('replay')),
              patch('signal.pidfd_send_signal', side_effect=AssertionError('recover signaled'))):
            recovered = asyncio.run(ManagedRecovery(reopened).recover())
            assert recovered.phase == 'stopping' and not recovered.stopped
            stopped = asyncio.run(release_during_wait(ManagedStop(reopened), gate))
        assert stopped.stopped and launches(files) == {gate.result.state.launch_id}


def test_observes_same_replacement_when_interrupted_after_spawn(tmp_path: Path) -> None:
    # Given the normal replacement process has spawned before its parent's next phase publication.
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, old):
        phase = ManagedStart._phase
        failure = FalsyCancellation()

        def interrupt(
            starter: ManagedStart, state: CtrlState, next_phase: CtrlPhase, lock: CtrlLock,
        ) -> CtrlState:
            if next_phase == 'starting' and state.previous_launch_id is not None:
                raise failure
            return phase(starter, state, next_phase, lock)

        # When the controller disappears after spawn, the child's reservation remains authoritative.
        with (patch.object(ManagedStart, '_phase', interrupt),
              pytest.raises(asyncio.CancelledError) as raised):
            asyncio.run(ManagedReload(files, processes).reload(ReloadRequest()))
        assert raised.value is failure
        state = files.read(CtrlState)
        assert state is not None and state.previous_launch_id == old.state.launch_id
        assert state.launch_id != old.state.launch_id and state.phase == 'interrupted'
        # Then reopened wait observes exactly that replacement and never creates another launch.
        with (open_ctrl_files(tmp_path) as reopened,
              patch('relay_engine.infrastructure.ctrl_process.CtrlProcesses.spawn',
                    side_effect=AssertionError('replay')),
              patch('signal.pidfd_send_signal', side_effect=AssertionError('wait signaled'))):
            asyncio.run(ManagedRecovery(reopened).recover())
            observed = asyncio.run(ManagedStop(reopened).wait(wait_seconds=15))
        assert observed.ready and observed.state is not None
        assert observed.state.launch_id == state.launch_id
        assert launches(files) == {old.state.launch_id, state.launch_id}


def test_requires_wait_when_unregistered_reservation_is_still_held(tmp_path: Path) -> None:
    # Given a held registration gap with no verified running process.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        # When reload is requested; Then it preserves the gap and starts or stops nothing.
        with (files.lock('reservation', launch_id=intent.launch_id),
              patch('signal.pidfd_send_signal', side_effect=AssertionError('signal')),
              patch('relay_engine.infrastructure.ctrl_process.CtrlProcesses.spawn',
                    side_effect=AssertionError('spawn'))):
            result = asyncio.run(ManagedReload(files).reload(ReloadRequest()))
        assert not result.ready and result.action == 'wait'
        assert launches(files) == {intent.launch_id}
