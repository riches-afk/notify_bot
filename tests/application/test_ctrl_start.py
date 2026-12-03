import asyncio
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_preparation import prepare_start
from relay_engine.application.ctrl_start import ManagedStart, StartRequest
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent, CtrlState
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError, CtrlPhase
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.application.ctrl_gated_fixture import gated_start
from tests.application.ctrl_start_fixture import minimal_config, prepared_launch


class FalsySpawnError(ProcessError):
    def __bool__(self) -> bool:
        return False


def test_prepares_without_engine_io_when_minimal_configuration_is_valid(tmp_path: Path) -> None:
    # Given provider-free real configuration and a safe existing DB parent.
    with open_ctrl_files(tmp_path, create=True) as files:
        path = minimal_config(tmp_path)
        before, environment = set(path.parent.rglob('*')), dict(os.environ)
        # When startup preflight runs, forbidden side effects must never be entered.
        with (patch('relay_engine.infrastructure.sqlite_connection.sqlite3.connect',
                    side_effect=AssertionError('SQLite opened')),
              patch('relay_engine.infrastructure.runtime_sidecar.open_runtime_owner',
                    side_effect=AssertionError('owner opened'))):
            intent = prepare_start(files, path)
        # Then the complete binding exists only in memory, with no provider/storage work.
        assert intent.database_path == str(path.parent / 'inbox.db')
        assert intent.database_identity is None
        assert set(path.parent.rglob('*')) == before
        assert dict(os.environ) == environment


def test_rejects_missing_parent_when_start_is_preflighted(tmp_path: Path) -> None:
    # Given the engine could normally create this parent, but managed start must pin it first.
    with open_ctrl_files(tmp_path, create=True) as files:
        path = minimal_config(tmp_path)
        path.write_text(f'schema_version: 1\nstorage: {{sqlite_path: {tmp_path}/absent/db}}\n')
        # When preparing, no parent is created.
        with pytest.raises(CtrlError) as raised:
            prepare_start(files, path)
        # Then the caller gets a safe binding error and can prepare the directory explicitly.
        assert raised.value.category == 'binding'
        assert not (tmp_path / 'absent').exists()


def test_preserves_interrupted_phase_when_spawn_never_happens(tmp_path: Path) -> None:
    # Given a controller is interrupted at the spawn boundary.
    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path), wait_seconds=0.01)
        processes = CtrlProcesses(files)
        # When start loses its controller before creating a child.
        with (patch.object(processes, 'spawn', side_effect=KeyboardInterrupt),
              pytest.raises(KeyboardInterrupt)):
            asyncio.run(ManagedStart(files, processes).start(request))
        # Then the durable intent and original phase remain inspectable without replay.
        state = files.read(CtrlState)
        assert state is not None
        assert (state.phase, state.interrupted_from) == ('interrupted', 'registering')
        assert files.read(CtrlIntent, launch_id=state.launch_id) is not None
        assert files.read(CtrlChild, launch_id=state.launch_id) is None
        with files.lock('reservation', launch_id=state.launch_id) as lock:
            assert isinstance(lock, CtrlLock)


def test_blocks_duplicate_when_reservation_precedes_registration(tmp_path: Path) -> None:
    # Given a launch whose reserved child has not published registration.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        processes = CtrlProcesses(files)
        request = StartRequest(Path(intent.config_path), wait_seconds=0.01)
        # When another start arrives, it must observe pending rather than spawn.
        with (files.lock('reservation', launch_id=intent.launch_id) as held,
              patch.object(processes, 'spawn', side_effect=AssertionError('duplicate spawn'))):
            assert isinstance(held, CtrlLock)
            result = asyncio.run(ManagedStart(files, processes).start(request))
        # Then timeout leaves the same intent and explicit registration phase.
        assert not result.ready
        assert result.state.launch_id == intent.launch_id
        assert result.state.phase == 'registering'


def test_requires_explicit_reconciliation_when_reservation_is_free(tmp_path: Path) -> None:
    # Given an interrupted launch with no remaining reserved child.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        processes = CtrlProcesses(files)
        # When repeated start observes the unresolved record.
        with patch.object(processes, 'spawn', side_effect=AssertionError('replayed start')):
            result = asyncio.run(ManagedStart(files, processes).start(
                StartRequest(Path(intent.config_path), wait_seconds=0.01),
            ))
        # Then it remains explicit pending evidence for T4 recover, without inventing exit status.
        assert not result.ready
        assert result.exit is None
        assert result.state.phase == 'registering'


def test_rejects_conflicting_request_when_launch_is_unresolved(tmp_path: Path) -> None:
    # Given an unresolved launch bound to the selected config.
    with open_ctrl_files(tmp_path, create=True) as files:
        prepared_launch(files)
        before = files.read(CtrlState)
        # When a different config is requested, even missing, it cannot replace that launch.
        with pytest.raises(CtrlError) as raised:
            asyncio.run(ManagedStart(files).start(StartRequest(tmp_path / 'other.yaml')))
        # Then binding conflict is reported without reading the replacement YAML.
        assert raised.value.category == 'binding'
        assert files.read(CtrlState) == before


def test_preserves_reserved_spawn_when_phase_publication_is_interrupted(tmp_path: Path) -> None:
    # Given a real reserved child, held before it enters the production entrypoint.
    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path), wait_seconds=0.01)
        original = ManagedStart._phase

        def phase(
            starter: ManagedStart, state: CtrlState, next_phase: CtrlPhase, lock: CtrlLock,
        ) -> CtrlState:
            if next_phase == 'starting':
                raise KeyboardInterrupt
            return original(starter, state, next_phase, lock)

        # When the parent is interrupted immediately after real spawn but before phase publication.
        with (patch.object(ManagedStart, '_phase', phase), pytest.raises(KeyboardInterrupt),
              gated_start(files, request)):
            pytest.fail('interruption was lost')
        # Then cleanup can consume durable stop, register gracefully and exit without engine work.
        state = files.read(CtrlState)
        assert state is not None
        assert (state.phase, state.interrupted_from) == ('interrupted', 'registering')
        assert files.read(CtrlChild, launch_id=state.launch_id) is not None
        assert not (tmp_path / 'runtime/inbox.db').exists()


def test_preserves_first_cancellation_when_cleanup_is_interrupted(tmp_path: Path) -> None:
    # Given an observation cancellation followed by a second interruption during persistence.
    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path), wait_seconds=0.01)
        failure = asyncio.CancelledError('first cancellation')

        async def cancelled(delay: float) -> None:
            raise failure

        # When the original controller unwinds while its real child still holds the reservation.
        with (patch('relay_engine.application.ctrl_start.asyncio.sleep', cancelled),
              patch.object(ManagedStart, '_interrupt', side_effect=KeyboardInterrupt),
              pytest.raises(asyncio.CancelledError) as raised, gated_start(files, request)):
            pytest.fail('cancellation was lost')
        # Then the first exception is retained and startup's last durable phase stays explicit.
        assert raised.value is failure
        state = files.read(CtrlState)
        assert state is not None and state.phase == 'starting'


def test_serializes_launch_when_two_controllers_start_simultaneously(tmp_path: Path) -> None:
    async def scenario() -> None:
        # Given independent controllers sharing one pinned workspace.
        with open_ctrl_files(tmp_path, create=True) as files:
            request = StartRequest(minimal_config(tmp_path), wait_seconds=15)
            first, second = CtrlProcesses(files), CtrlProcesses(files)
            try:
                # When both explicit starts compete for lifecycle ownership.
                results = await asyncio.gather(ManagedStart(files, first).start(request),
                                               ManagedStart(files, second).start(request))
                # Then both report one exact child and a single durable launch directory.
                assert all(result.ready for result in results)
                assert results[0].child == results[1].child
                assert results[0].state.launch_id == results[1].state.launch_id
                assert len(tuple((tmp_path / 'runtime/notify_bot_ctrl/launches').iterdir())) == 1
            finally:
                state = files.read(CtrlState)
                if state is not None:
                    with first.open(state.launch_id) as handle:
                        handle.terminate()
                        assert handle.wait(15) is not None
                    first.reap()
    asyncio.run(scenario())


def test_spawns_nothing_when_pidfd_capability_is_unavailable(tmp_path: Path) -> None:
    # Given local configuration but no managed-process capability.
    with open_ctrl_files(tmp_path, create=True) as files:
        path = minimal_config(tmp_path)
        processes = CtrlProcesses(files)
        # When capability preflight fails, intent publication and spawn must not happen.
        with (patch.object(processes, 'preflight', side_effect=ProcessError('capability')),
              pytest.raises(ProcessError)):
            asyncio.run(ManagedStart(files, processes).start(StartRequest(path)))
        # Then no unresolved operation was created.
        assert files.read(CtrlState) is None


def test_keeps_live_pending_child_when_startup_observation_times_out(tmp_path: Path) -> None:
    # Given the production entrypoint is held before registration by a test-only gate.
    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path), wait_seconds=0.01)
        with gated_start(files, request) as gate:
            launch = gate.result.state.launch_id
            # When a second controller observes the same still-reserved launch.
            with patch.object(CtrlProcesses, 'spawn', side_effect=AssertionError('duplicate')):
                repeated = asyncio.run(ManagedStart(files).start(request))
            # Then neither timeout signals the child, and later readiness belongs to that launch.
            assert not gate.result.ready and not repeated.ready
            assert repeated.state.launch_id == launch
            assert gate.child.wait(0) is None
            with files.lock('reservation', launch_id=launch) as held:
                assert held == CtrlBusy('reservation')
            gate.channel.sendall(b'R')
            ready = asyncio.run(ManagedStart(files).start(
                StartRequest(request.config_path, wait_seconds=15),
            ))
            assert ready.ready and ready.state.launch_id == launch


def test_keeps_original_error_when_interruption_recording_is_interrupted(tmp_path: Path) -> None:
    # Given a primary spawn failure followed by a second controller interruption.
    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path))
        processes = CtrlProcesses(files)
        failure = FalsySpawnError('spawn')
        # When durable interruption recording also raises.
        with (patch.object(processes, 'spawn', side_effect=failure),
              patch.object(ManagedStart, '_interrupt', side_effect=KeyboardInterrupt),
              pytest.raises(ProcessError) as raised):
            asyncio.run(ManagedStart(files, processes).start(request))
        # Then the original error identity is retained, with an explicit unresolved phase.
        assert raised.value is failure
        state = files.read(CtrlState)
        assert state is not None and state.phase == 'registering'
        assert failure.diagnostic is not None
        assert failure.diagnostic.code == 'process_spawn_failed'
        assert failure.diagnostic.effects.child_spawned is None


def test_rejects_changed_yaml_when_spawned_child_has_not_registered(tmp_path: Path) -> None:
    # Given a real spawned child still held before the closed production entrypoint.
    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path), wait_seconds=0.01)
        with gated_start(files, request) as gate:
            request.config_path.write_text(request.config_path.read_text() + '# changed bytes\n')
            # When the child is released with a stale full-file digest.
            gate.channel.sendall(b'R')
            assert gate.channel.recv(1) == b'F'
            gate.channel.sendall(b'X')
            exited = gate.child.wait(15)
            # Then it fails closed, unregistered, and never opens the data-plane database.
            assert exited is not None and exited.exit_code == 1
            assert files.read(CtrlChild, launch_id=gate.result.state.launch_id) is None
            assert not (tmp_path / 'runtime/inbox.db').exists()


def test_real_child_remains_managed_when_controller_is_reopened(tmp_path: Path) -> None:
    # Given the production fixed-module child and the existing provider-free Runtime.
    before = set(Path('/proc/self/fd').iterdir())
    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path), wait_seconds=15)
        processes = CtrlProcesses(files)
        launch_id: str | None = None
        try:
            # When the first controller starts and closes its metadata scope.
            result = asyncio.run(ManagedStart(files, processes).start(request))
            launch_id = result.state.launch_id
            assert result.ready, result
        finally:
            if launch_id is None:
                state = files.read(CtrlState)
                launch_id = None if state is None else state.launch_id
            if launch_id is not None:
                with open_ctrl_files(tmp_path) as reopened:
                    observed = CtrlProcesses(reopened)
                    try:
                        # Then a new controller verifies that exact live child and stops by pidfd.
                        with observed.open(launch_id) as handle:
                            assert result.child is not None
                            assert handle.identity == result.child.identity
                            assert handle.terminate()
                            assert handle.wait(15) is not None
                    finally:
                        processes.reap()
                with files.lock('reservation', launch_id=launch_id) as released:
                    assert released != CtrlBusy('reservation')
    assert set(Path('/proc/self/fd').iterdir()) == before
