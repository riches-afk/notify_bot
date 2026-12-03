import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Literal, assert_never

import pytest

from relay_engine.application.ctrl_forwarding import require_idle
from relay_engine.application.matrix_identity_guard import stopped_controller
from relay_engine.domain.ctrl_state import CtrlChild, CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError, CtrlPhase
from relay_engine.domain.runtime_status import FileIdentity
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_foreground import operation_reservation
from relay_engine.infrastructure.runtime_identity import process_identity
from tests.infrastructure.ctrl_process_fixture import prepare


@pytest.fixture
def controller(tmp_path: Path) -> Iterator[CtrlFiles]:
    with open_ctrl_files(tmp_path, create=True) as files:
        prepare(files)
        yield files


def publish_phase(files: CtrlFiles, phase: CtrlPhase) -> CtrlState:
    state = CtrlState(
        version=2, workspace=files.workspace, launch_id='launch-1', operation_id='op-1',
        operation='start', phase=phase, updated_at_ms=1,
        interrupted_from='starting' if phase == 'interrupted' else None,
    )
    with files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        files.write(state, lock)
    return state


@pytest.mark.parametrize('runtime_exists', [False, True])
def test_keeps_workspace_unchanged_when_controller_root_is_absent(
    tmp_path: Path, runtime_exists: bool,
) -> None:
    # Given a workspace without controller storage, optionally with a private runtime directory.
    if runtime_exists:
        (tmp_path / 'runtime').mkdir(mode=0o700)
    before = tuple(tmp_path.rglob('*'))
    # When the standalone service holds its controller guard.
    with stopped_controller(tmp_path):
        pass
    # Then cold discovery has created no directory, file or lock.
    assert tuple(tmp_path.rglob('*')) == before


def test_holds_both_leases_when_exited_launch_is_guarded(controller: CtrlFiles) -> None:
    # Given exited metadata and the foreground lease already retained by the controller wrapper.
    state = publish_phase(controller, 'exited')
    workspace = Path(controller.workspace.path)
    # When a foreground child enters the shared service guard.
    with (operation_reservation(controller), open_ctrl_files(workspace) as contender,
          stopped_controller(workspace)):
        # Then managed admission and last-launch reservation stay excluded through yield.
        with contender.lock() as lock:
            assert lock == CtrlBusy('controller')
        with contender.lock('reservation', launch_id=state.launch_id) as reservation:
            assert reservation == CtrlBusy('reservation')


def test_holds_controller_lease_when_existing_root_has_no_state(controller: CtrlFiles) -> None:
    # Given a valid controller root with no published launch state.
    workspace = Path(controller.workspace.path)
    # When the guard admits the operation; Then controller admission remains excluded.
    with stopped_controller(workspace), controller.lock() as contender:
        assert contender == CtrlBusy('controller')


@pytest.mark.parametrize('phase', [
    'prepared', 'registering', 'starting', 'running', 'stopping', 'interrupted', 'unknown',
])
def test_rejects_operation_when_recorded_phase_is_not_exited(
    controller: CtrlFiles, phase: CtrlPhase,
) -> None:
    # Given a non-exited launch even though its reservation is presently free.
    state = publish_phase(controller, phase)
    # When requesting ownership; Then no operation is admitted or replayed.
    with pytest.raises(CtrlError) as raised, stopped_controller(Path(controller.workspace.path)):
        pytest.fail('non-exited launch admitted')
    assert raised.value.category == 'binding'
    assert controller.read(CtrlState) == state
    assert controller.read(CtrlStopRequest, launch_id=state.launch_id) is None


def test_rejects_operation_when_another_controller_holds_its_lock(controller: CtrlFiles) -> None:
    # Given an exited launch and an independent controller transaction.
    publish_phase(controller, 'exited')
    # When the service competes for ownership; Then it fails without waiting or stopping.
    with (controller.lock(), pytest.raises(CtrlError) as raised,
          stopped_controller(Path(controller.workspace.path))):
        pytest.fail('busy controller admitted')
    assert raised.value.category == 'lock'


def test_rejects_operation_when_inherited_reservation_outlives_its_original_fd(
    controller: CtrlFiles,
) -> None:
    # Given exited metadata but a duplicated child lease surviving its original descriptor.
    state = publish_phase(controller, 'exited')
    with controller.lock('reservation', launch_id=state.launch_id) as reservation:
        assert isinstance(reservation, CtrlLock)
        inherited = os.dup(reservation.descriptor)
    try:
        # When the service checks physical reservation release; Then metadata cannot grant entry.
        with (pytest.raises(CtrlError) as raised,
              stopped_controller(Path(controller.workspace.path))):
            pytest.fail('inherited reservation admitted')
        assert raised.value.category == 'binding'
    finally:
        os.close(inherited)


@pytest.mark.parametrize('exited', [False, True])
def test_requires_physical_exit_when_registered_child_has_released_its_lock(
    controller: CtrlFiles, exited: bool,
) -> None:
    # Given exited metadata and a registered child with a released reservation.
    state = publish_phase(controller, 'exited')
    with subprocess.Popen(
        [sys.executable, '-c', 'import sys; sys.stdin.buffer.read(1)'],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as child:
        try:
            with controller.lock('reservation', launch_id=state.launch_id) as reservation:
                assert isinstance(reservation, CtrlLock)
                controller.write(CtrlChild(
                    version=2, workspace=controller.workspace, launch_id=state.launch_id,
                    identity=process_identity(child.pid), effective_uid=os.geteuid(),
                    reservation=reservation.identity, status='registered', registered_at_ms=1,
                ), reservation)
            if exited:
                assert child.stdin is not None
                child.stdin.close()
                assert child.wait(timeout=5) == 0
            # When the guard checks the recorded process rather than only its lock.
            if exited:
                with stopped_controller(Path(controller.workspace.path)):
                    pass
            else:
                with (pytest.raises(CtrlError),
                      stopped_controller(Path(controller.workspace.path))):
                    pytest.fail('live registered child admitted')
                # Then admission has neither stopped nor admitted the live child.
                assert child.poll() is None
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)


@pytest.mark.parametrize('damage', ['v1', 'corrupt', 'unknown_phase'])
def test_rejects_operation_when_state_record_is_obsolete_or_invalid(
    controller: CtrlFiles, damage: Literal['v1', 'corrupt', 'unknown_phase'],
) -> None:
    # Given a private state file whose persisted record cannot prove an exited launch.
    state = publish_phase(controller, 'exited')
    match damage:
        case 'v1':
            raw = state.model_dump_json().replace('"version":2', '"version":1')
        case 'corrupt':
            raw = '{broken'
        case 'unknown_phase':
            raw = state.model_dump_json().replace('"phase":"exited"', '"phase":"future"')
        case unreachable:
            assert_never(unreachable)
    path = Path(controller.workspace.path) / 'runtime/notify_bot_ctrl/state.json'
    path.write_text(raw)
    # When loading the guard; Then invalid observations fail closed.
    with pytest.raises(CtrlError) as raised, stopped_controller(Path(controller.workspace.path)):
        pytest.fail('invalid state admitted')
    assert raised.value.category == 'record'


@pytest.mark.parametrize('obsolete', [False, True])
def test_rejects_operation_when_child_registration_cannot_bind_the_last_lease(
    controller: CtrlFiles, obsolete: bool,
) -> None:
    # Given exited state with a malformed or foreign child reservation binding.
    state = publish_phase(controller, 'exited')
    with controller.lock('reservation', launch_id=state.launch_id) as reservation:
        assert isinstance(reservation, CtrlLock)
        binding = reservation.identity
        if not obsolete:
            binding = FileIdentity(binding.device, binding.inode + 1)
        child = CtrlChild(
            version=2, workspace=controller.workspace, launch_id=state.launch_id,
            identity=process_identity(os.getpid()), effective_uid=os.geteuid(),
            reservation=binding, status='registered', registered_at_ms=1,
        )
        controller.write(child, reservation)
    if obsolete:
        path = (Path(controller.workspace.path) / 'runtime/notify_bot_ctrl/launches'
                / state.launch_id / 'child.json')
        path.write_text(child.model_dump_json().replace('"version":2', '"version":1'))
    # When checking the last launch; Then a free root lock cannot substitute valid child evidence.
    with pytest.raises(CtrlError) as raised, stopped_controller(Path(controller.workspace.path)):
        pytest.fail('invalid registration admitted')
    assert raised.value.category == ('record' if obsolete else 'binding')


@pytest.mark.parametrize('component', ['runtime', 'runtime/notify_bot_ctrl'])
@pytest.mark.parametrize('damage', ['mode', 'symlink', 'dangling'])
def test_rejects_discovery_when_existing_directory_is_unsafe(
    tmp_path: Path, component: str, damage: Literal['mode', 'symlink', 'dangling'],
) -> None:
    # Given existing storage whose directory provenance is unsafe, including dangling symlinks.
    with open_ctrl_files(tmp_path, create=True):
        pass
    path = tmp_path / component
    match damage:
        case 'mode':
            path.chmod(0o755)
        case 'symlink':
            retired = path.with_name(path.name + '-retired')
            path.rename(retired)
            path.symlink_to(retired)
        case 'dangling':
            path.rename(path.with_name(path.name + '-retired'))
            path.symlink_to(path.with_name('absent'))
        case unreachable:
            assert_never(unreachable)
    # When cold discovery runs; Then unsafe paths are never classified as absent.
    with pytest.raises(CtrlError) as raised, stopped_controller(tmp_path):
        pytest.fail('unsafe directory admitted')
    assert raised.value.category == 'ownership'


@pytest.mark.parametrize('name', ['controller.lock', 'history.lock', 'launches'])
def test_rejects_discovery_when_existing_controller_storage_is_incomplete(
    tmp_path: Path, name: str,
) -> None:
    # Given an existing controller root missing one required stable entry.
    with open_ctrl_files(tmp_path, create=True):
        pass
    path = tmp_path / 'runtime/notify_bot_ctrl' / name
    if path.is_dir():
        path.rmdir()
    else:
        path.unlink()
    # When discovering it; Then nested ENOENT does not mean the controller root is absent.
    with pytest.raises(CtrlError) as raised, stopped_controller(tmp_path):
        pytest.fail('incomplete controller root admitted')
    assert raised.value.category == 'ownership'


def test_releases_both_leases_when_caller_raises_its_original_error(controller: CtrlFiles) -> None:
    # Given an exited launch and a caller failure inside the protected operation.
    state = publish_phase(controller, 'exited')
    failure = CtrlError('publication')
    # When the caller unwinds; Then preserve the error and release both scoped leases.
    with (pytest.raises(CtrlError) as raised,
          stopped_controller(Path(controller.workspace.path))):
        raise failure
    assert raised.value is failure
    with (controller.lock() as lock,
          controller.lock('reservation', launch_id=state.launch_id) as reservation):
        assert isinstance(lock, CtrlLock)
        assert isinstance(reservation, CtrlLock)


def test_keeps_require_idle_as_a_short_probe_when_shared_checks_accept_exit(
    controller: CtrlFiles,
) -> None:
    # Given the existing controller wrapper's public idle check and an exited launch.
    state = publish_phase(controller, 'exited')
    # When probing; Then the wrapper retains its short-check lifetime.
    require_idle(controller)
    with (controller.lock() as lock,
          controller.lock('reservation', launch_id=state.launch_id) as reservation):
        assert isinstance(lock, CtrlLock)
        assert isinstance(reservation, CtrlLock)
