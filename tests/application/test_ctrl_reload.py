import asyncio
from pathlib import Path
from time import monotonic
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_recovery import ManagedRecovery
from relay_engine.application.ctrl_reload import ManagedReload, ReloadRequest
from relay_engine.application.ctrl_start import ManagedStart
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.contracts.ctrl_process import ProcessError, ProcessExit
from relay_engine.domain.ctrl_state import CtrlIntent, CtrlSettings, CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import OwnedChild
from tests.application.ctrl_reload_fixture import launches, running
from tests.application.ctrl_start_fixture import prepared_launch
from tests.application.ctrl_stop_fixture import ready_gate


def test_replaces_real_child_when_recorded_binding_is_reloaded(tmp_path: Path) -> None:
    # Given a production child whose initially absent DB now exists, plus different settings.
    before = set(Path('/proc/self/fd').iterdir())
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, old):
        old_id = old.state.launch_id
        intent = files.read(CtrlIntent, launch_id=old_id)
        assert intent is not None and intent.database_identity is None
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            files.write(CtrlSettings(
                version=2, workspace=files.workspace,
                selected_config=str(tmp_path / 'runtime/unused.yaml'),
            ), lock)
        original = processes.spawn

        def spawn(launch_id: str) -> OwnedChild:
            # The independent physical-exit and reservation contracts must both hold at spawn.
            with files.lock('reservation', launch_id=old_id) as reservation:
                assert isinstance(reservation, CtrlLock)
            assert old.child is not None
            assert not Path(f'/proc/{old.child.identity.pid}').exists()
            with files.lock() as busy:
                assert busy == CtrlBusy('controller')
            return original(launch_id)

        # When reload runs under one stable lock and the retained T2 adapter.
        with patch.object(processes, 'spawn', spawn):
            result = asyncio.run(ManagedReload(files, processes).reload(ReloadRequest()))
        # Then the old exit is clean and readiness belongs to a distinct launch and engine run.
        assert result.ready and result.replacement is not None
        assert result.previous.stopped and result.previous.exit == ProcessExit(0)
        assert result.state is not None and result.state.previous_launch_id == old_id
        assert result.state.launch_id != old_id
        assert result.state.operation == 'reload'
        new = result.replacement.child
        assert new is not None and old.child is not None
        assert new.readiness is not None and old.child.readiness is not None
        assert new.readiness.run_id != old.child.readiness.run_id
        assert new.readiness.database == old.child.readiness.database
        new_intent = files.read(CtrlIntent, launch_id=result.state.launch_id)
        assert new_intent is not None
        assert new_intent.operation_id == result.state.operation_id
        assert new_intent.config_path == intent.config_path
        request = files.read(CtrlStopRequest, launch_id=old_id)
        assert request is not None and request.operation_id == result.state.operation_id
        assert launches(files) == {old_id, result.state.launch_id}
    assert set(Path('/proc/self/fd').iterdir()) == before


@pytest.mark.parametrize('fault', ['config', 'database', 'capability'])
def test_preserves_healthy_old_child_when_preflight_fails(
    tmp_path: Path, fault: Literal['config', 'database', 'capability'],
) -> None:
    # Given a healthy old child and an invalid replacement input or unavailable capability.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        candidate = tmp_path / 'runtime/candidate.yaml'
        candidate.write_text(gate.request.config_path.read_text())
        match fault:
            case 'config':
                candidate.write_text('invalid: [')
            case 'database':
                candidate.write_text(
                    f'schema_version: 1\nstorage: {{sqlite_path: {tmp_path}/runtime/other.db}}\n',
                )
            case 'capability':
                assert candidate.is_file()
            case unreachable:
                assert_never(unreachable)
        processes = gate.starter.processes
        assert asyncio.run(ManagedRecovery(files, processes).recover()).ready
        before = files.read(CtrlState)
        # When local preflight rejects the request, no stop or spawn may occur.
        with (patch.object(processes, 'spawn', side_effect=AssertionError('spawn')),
              patch.object(processes, 'preflight', side_effect=(
                  ProcessError('capability') if fault == 'capability' else None)),
              pytest.raises((CtrlError, ConfigurationError, ProcessError)) as raised):
            asyncio.run(ManagedReload(files, processes).reload(ReloadRequest(candidate)))
        # Then the exact old process stays ready with no durable stop request or new intent.
        assert gate.child.wait(0) is None
        assert files.read(CtrlStopRequest, launch_id=gate.result.state.launch_id) is None
        assert files.read(CtrlState) == before
        assert launches(files) == {gate.result.state.launch_id}
        failure = raised.value
        assert isinstance(failure, (CtrlError, ConfigurationError, ProcessError))
        diagnostic = failure.diagnostic
        assert diagnostic is not None and diagnostic.stage == 'reload_before_stop'
        assert diagnostic.effects.stop_request_written is False
        assert diagnostic.effects.previous_stopped is None
        assert diagnostic.effects.replacement_started is False
        assert diagnostic.effects.signal_sent is False


def test_leaves_old_in_finalizer_when_reload_budget_expires(tmp_path: Path) -> None:
    # Given a real Runtime whose interpreter finalizer cannot finish until explicitly released.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        clock = monotonic()
        try:
            # When reload requests graceful stop but its observation deadline expires.
            with patch('relay_engine.application.ctrl_reload.monotonic', lambda: clock):
                result = asyncio.run(ManagedReload(files, gate.starter.processes).reload(
                    ReloadRequest(wait_seconds=0.1),
                ))
            # Then no replacement exists despite engine cleanup and owner release.
            assert gate.channel.recv(1) == b'F'
            assert not result.ready and result.action == 'wait'
            assert not result.previous.stopped and result.previous.exit is None
            assert launches(files) == {gate.result.state.launch_id}
            gate.channel.sendall(b'Q')
            assert gate.channel.recv(1) == b'A'
            assert gate.child.wait(0) is None
        finally:
            state = files.read(CtrlState)
            if state is not None and state.launch_id != gate.result.state.launch_id:
                gate.channel.sendall(b'X')
                stopped = asyncio.run(ManagedStop(files, gate.starter.processes).stop(
                    wait_seconds=15,
                ))
                assert stopped.stopped


@pytest.mark.parametrize('state', ['absent', 'stopped', 'pending'])
def test_requires_explicit_action_when_launch_is_not_running(tmp_path: Path, state: str) -> None:
    # Given no launch, a safely settled launch, or an unresolved registration gap.
    with open_ctrl_files(tmp_path, create=True) as files:
        if state != 'absent':
            prepared_launch(files)
        if state == 'stopped':
            asyncio.run(ManagedStop(files).wait(wait_seconds=1))
        # When reload is requested, neither missing configuration nor pending state is replayed.
        with patch.object(ManagedStart, 'start', side_effect=AssertionError('start replay')):
            result = asyncio.run(ManagedReload(files).reload(ReloadRequest()))
        # Then the caller gets a safe start action, never an implicit replacement.
        assert not result.ready and result.action == 'start'
        assert result.replacement is None
        assert len(launches(files)) == (0 if state == 'absent' else 1)


@pytest.mark.parametrize('wait', [0, -1, float('nan'), float('inf')])
def test_rejects_budget_when_reload_request_is_invalid(tmp_path: Path, wait: float) -> None:
    # Given no process; When input is invalid; Then it fails before metadata mutation.
    with open_ctrl_files(tmp_path, create=True) as files, pytest.raises(ValueConstraintError):
        asyncio.run(ManagedReload(files).reload(ReloadRequest(wait_seconds=wait)))
    assert not (tmp_path / 'runtime/inbox.db').exists()
