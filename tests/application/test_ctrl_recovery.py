import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_recovery import ManagedRecovery
from relay_engine.application.ctrl_start import StartRequest
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.contracts.ctrl_process import ProcessExit
from relay_engine.domain.ctrl_state import CtrlChild, CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.application.ctrl_gated_fixture import gated_start
from tests.application.ctrl_start_fixture import minimal_config, prepared_launch
from tests.application.ctrl_stop_fixture import ready_gate


def test_settles_absence_when_unregistered_reservation_is_verified_free(tmp_path: Path) -> None:
    # Given an interrupted reload with no possible reserved child and no replacement intent.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            state = files.read(CtrlState)
            assert state is not None
            files.write(state.model_copy(update={
                'operation': 'reload', 'phase': 'interrupted', 'interrupted_from': 'registering',
            }), lock)
        # When explicit recovery runs repeatedly, it cannot spawn, signal or replay reload.
        with (patch.object(CtrlProcesses, 'spawn', side_effect=AssertionError('replay')),
              patch('signal.pidfd_send_signal', side_effect=AssertionError('signal'))):
            first = asyncio.run(ManagedRecovery(files).recover())
            second = asyncio.run(ManagedRecovery(files).recover())
        # Then absence is proven, with historical code unknown and transaction retained.
        assert first.stopped and second.stopped
        assert first.state is not None
        assert first.state.phase == 'exited'
        assert first.exit == second.exit == ProcessExit(None)
        assert first.state == second.state
        assert first.state.launch_id == intent.launch_id and first.state.operation == 'reload'


def test_reports_unresolved_when_reserved_child_has_no_registration(tmp_path: Path) -> None:
    # Given a real inherited reservation with a child held before registration.
    with (open_ctrl_files(tmp_path, create=True) as files,
          gated_start(files, StartRequest(minimal_config(tmp_path), wait_seconds=0.01)) as gate):
        state = files.read(CtrlState)
        # When read-only status and explicit recover inspect the same evidence.
        status = asyncio.run(ManagedRecovery(files).status())
        assert files.read(CtrlState) == state
        result = asyncio.run(ManagedRecovery(files).recover())
        # Then no reservation release or exit is fabricated.
        assert status.phase == result.phase == 'unknown'
        assert not result.stopped and result.exit is None
        assert gate.child.wait(0) is None


def test_reports_exact_readiness_when_current_configuration_is_deleted(tmp_path: Path) -> None:
    # Given the exact registered child and DB binding, but unusable current selections.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        gate.request.config_path.unlink()
        before = files.read(CtrlState)
        # When process status uses only the recorded database; Then no current config is read.
        with patch('relay_engine.application.ctrl_preparation.prepare_start',
                   side_effect=AssertionError('current configuration')):
            result = asyncio.run(ManagedRecovery(files).status())
        assert result.ready and result.phase == 'running'
        assert result.child is not None and result.child.identity.pid == gate.child.pid
        assert files.read(CtrlState) == before


@pytest.mark.parametrize('damage', ['ticks', 'boot', 'namespace'])
def test_fails_closed_when_registered_identity_is_stale(tmp_path: Path, damage: str) -> None:
    # Given a real registered child whose persisted identity no longer matches.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        launch = gate.result.state.launch_id
        child = files.read(CtrlChild, launch_id=launch)
        assert child is not None
        identities = {
            'ticks': replace(child.identity, start_ticks=child.identity.start_ticks + 1),
            'boot': replace(child.identity, boot_id='previous-boot'),
            'namespace': replace(child.identity, pid_namespace=files.workspace.identity),
        }
        # When OS identity observations change at the existing T2 boundary.
        with (patch('relay_engine.infrastructure.ctrl_process.process_identity',
                    return_value=identities[damage]),
              patch('signal.pidfd_send_signal', side_effect=AssertionError('retargeted signal'))):
            result = asyncio.run(ManagedRecovery(files).recover())
            stopped = asyncio.run(ManagedStop(files).stop(wait_seconds=0.01))
        # Then recovery and stop remain unresolved, and the actual child remains alive.
        assert result.phase == stopped.phase == 'unknown'
        assert result.exit is None and not stopped.stopped
        assert result.diagnostic is not None and stopped.diagnostic is not None
        assert result.diagnostic.code == stopped.diagnostic.code == 'process_identity_mismatch'
        assert gate.child.wait(0) is None


@pytest.mark.parametrize('damage', ['reservation-missing', 'reservation-link', 'intent',
                                     'child', 'state', 'stop-request'])
def test_preserves_evidence_when_metadata_or_provenance_is_corrupt(
    tmp_path: Path, damage: str,
) -> None:
    # Given a prepared launch with independently corrupted metadata or reservation provenance.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        root = tmp_path / 'runtime/notify_bot_ctrl'
        launch = root / 'launches' / intent.launch_id
        target = root / 'state.json' if damage == 'state' else launch / f'{damage}.json'
        if damage == 'reservation-missing':
            target = launch / 'reservation.lock'
            target.unlink()
        elif damage == 'reservation-link':
            target = launch / 'reservation.lock'
            target.rename(launch / 'original.lock')
            target.symlink_to('original.lock')
        else:
            target.write_bytes(b'{"version":99}')
            target.chmod(0o600)
        before = {path: path.read_bytes() for path in root.rglob('*.json')}
        # When lifecycle operations encounter it; Then they block without repair/deletion.
        for operation in (ManagedRecovery(files).recover, ManagedStop(files).stop):
            with pytest.raises(CtrlError):
                asyncio.run(operation())
        assert {path: path.read_bytes() for path in root.rglob('*.json')} == before


def test_settles_exit_when_registered_child_was_already_gone(tmp_path: Path) -> None:
    # Given registration outlives physical exit, with no pidfd retained by this controller.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        with gate.starter.processes.open(gate.result.state.launch_id) as handle:
            handle.terminate()
            assert gate.channel.recv(1) == b'F'
            gate.channel.sendall(b'X')
            assert handle.wait(15) == ProcessExit(0)
        # When a fresh controller observes physical absence with the original reservation free.
        result = asyncio.run(ManagedRecovery(files).recover())
        # Then lifecycle exit is known, but another controller's OS wait status stays unknown.
        assert result.phase == 'exited' and result.exit == ProcessExit(None) and result.stopped
        assert result.state is not None and result.state.phase == 'exited'


def test_keeps_stop_pending_when_runtime_cleanup_and_owner_release_are_complete(
    tmp_path: Path,
) -> None:
    # Given durable shutdown has reached a real interpreter finalizer.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        asyncio.run(ManagedStop(files).stop(wait_seconds=0.01))
        assert gate.channel.recv(1) == b'F'
        # When recovery sees stopped engine output/sidecar but no OS exit.
        result = asyncio.run(ManagedRecovery(files).recover())
        # Then it cannot settle or create a replacement, even on repeated reconciliation.
        assert result.phase == 'stopping' and not result.stopped and result.exit is None
        assert files.read(CtrlStopRequest, launch_id=gate.result.state.launch_id) is not None


def test_reports_absent_when_no_launch_exists(tmp_path: Path) -> None:
    # Given controller storage without a launch; When queried/recovered/stopped.
    with open_ctrl_files(tmp_path, create=True) as files:
        for operation in (ManagedRecovery(files).status, ManagedRecovery(files).recover,
                          ManagedStop(files).stop, ManagedStop(files).wait):
            result = asyncio.run(operation())
            # Then already stopped is a successful no-op with no fabricated record.
            assert result.stopped and result.state is None
            assert files.read(CtrlState) is None


def test_refuses_stopped_claim_when_dirty_state_has_a_held_reservation(tmp_path: Path) -> None:
    # Given metadata claiming exited while an unregistered child may still enter.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            state = files.read(CtrlState)
            assert state is not None
            files.write(state.model_copy(update={'phase': 'exited'}), lock)
        # When reconciliation checks real reservation evidence; Then stale phase cannot settle.
        with files.lock('reservation', launch_id=intent.launch_id):
            result = asyncio.run(ManagedRecovery(files).recover())
        assert result.phase == 'unknown' and not result.stopped and result.exit is None
