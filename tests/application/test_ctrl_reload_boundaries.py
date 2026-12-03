import asyncio
from pathlib import Path
from time import monotonic
from unittest.mock import patch

import pytest

from relay_engine.application import ctrl_preparation
from relay_engine.application.ctrl_recovery import ManagedRecovery
from relay_engine.application.ctrl_reload import ManagedReload, ReloadRequest
from relay_engine.application.ctrl_start import ManagedStart, StartRequest
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.contracts.ctrl_process import ProcessExit
from relay_engine.domain.ctrl_state import ControllerRecord, CtrlIntent, CtrlState, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import VerifiedProcess
from tests.application.ctrl_reload_fixture import launches, running
from tests.application.ctrl_stop_fixture import FalsyCancellation, ready_gate


@pytest.mark.parametrize('boundary', ['before-stop', 'after-stop'])
def test_rejects_changed_candidate_when_digest_pin_is_rechecked(
    tmp_path: Path, boundary: str,
) -> None:
    # Given a real old process and a valid candidate pinned by local preflight.
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, old):
        path = Path(files.workspace.path) / 'runtime/config.yaml'
        write, wait = CtrlFiles.write, VerifiedProcess.wait
        changed = False

        def change() -> None:
            nonlocal changed
            if not changed:
                path.write_text(path.read_text() + '# candidate changed\n')
                changed = True

        def publish(store: CtrlFiles, record: ControllerRecord, lock: CtrlLock) -> None:
            write(store, record, lock)
            if (isinstance(record, CtrlState) and record.operation == 'reload'
                    and boundary == 'before-stop'):
                change()

        def exited(handle: VerifiedProcess, seconds: float) -> ProcessExit | None:
            result = wait(handle, seconds)
            if result is not None and boundary == 'after-stop':
                change()
            return result

        # When bytes change across either irreversible boundary.
        with (patch.object(CtrlFiles, 'write', publish),
              patch.object(VerifiedProcess, 'wait', exited), pytest.raises(CtrlError) as raised):
            asyncio.run(ManagedReload(files, processes).reload(ReloadRequest()))
        # Then no replacement is created, and only the post-stop case has requested shutdown.
        assert raised.value.category == 'binding' and changed
        assert launches(files) == {old.state.launch_id}
        request = files.read(CtrlStopRequest, launch_id=old.state.launch_id)
        assert (request is not None) == (boundary == 'after-stop')
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None and diagnostic.code == 'record_binding_mismatch'
        assert diagnostic.stage == ('reload_after_stop' if boundary == 'after-stop'
                                    else 'reload_before_stop')
        assert diagnostic.effects.previous_stopped is (True if boundary == 'after-stop' else None)
        assert diagnostic.effects.stop_request_written is (boundary == 'after-stop')
        assert diagnostic.effects.replacement_started is False
        assert diagnostic.next_action == (
            'check_configuration_then_start' if boundary == 'after-stop' else 'check_configuration'
        )
        if boundary == 'before-stop':
            with processes.open(old.state.launch_id) as handle:
                assert handle.wait(0) is None
        else:
            state = files.read(CtrlState)
            assert state is not None and state.phase == 'exited'


@pytest.mark.parametrize('boundary', ['preflight', 'physical-exit'])
def test_creates_zero_replacement_intents_when_whole_budget_expires(
    tmp_path: Path, boundary: str,
) -> None:
    # Given a controllable clock at the real preflight or physical-exit boundary.
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, old):
        clock = [monotonic()]
        prepare, wait = ctrl_preparation.prepare_start, VerifiedProcess.wait

        def prepared(store: CtrlFiles, path: Path) -> CtrlIntent:
            intent = prepare(store, path)
            if boundary == 'preflight':
                clock[0] += 60
            return intent

        def exited(handle: VerifiedProcess, seconds: float) -> ProcessExit | None:
            result = wait(handle, seconds)
            if result is not None and boundary == 'physical-exit':
                clock[0] += 60
            return result

        # When all time is consumed, including precisely at the physical-exit observation.
        with (patch('relay_engine.application.ctrl_reload.monotonic', lambda: clock[0]),
              patch('relay_engine.application.ctrl_reload.prepare_start', prepared),
              patch.object(VerifiedProcess, 'wait', exited)):
            result = asyncio.run(ManagedReload(files, processes).reload(ReloadRequest()))
        # Then the whole-operation budget cannot reset before publishing a replacement.
        assert not result.ready and result.replacement is None
        assert launches(files) == {old.state.launch_id}
        request = files.read(CtrlStopRequest, launch_id=old.state.launch_id)
        assert (request is not None) == (boundary == 'physical-exit')
        diagnostic = result.previous.diagnostic
        assert diagnostic is not None and diagnostic.code == 'observation_deadline'
        assert diagnostic.stage == ('reload_after_stop' if boundary == 'physical-exit'
                                    else 'reload_before_stop')
        assert diagnostic.effects.previous_stopped is (
            True if boundary == 'physical-exit' else None
        )
        assert diagnostic.effects.stop_request_written is (boundary == 'physical-exit')
        assert diagnostic.effects.replacement_started is False


@pytest.mark.parametrize('boundary', ['before-intent', 'after-intent', 'after-state'])
def test_never_replays_when_replacement_publication_is_interrupted(
    tmp_path: Path, boundary: str,
) -> None:
    # Given a real old child and interruption around replacement intent publication.
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, old):
        failure = FalsyCancellation()
        create, write = CtrlFiles.create_launch, CtrlFiles.write

        def directory(store: CtrlFiles, launch_id: str, lock: CtrlLock) -> None:
            if boundary == 'before-intent':
                raise failure
            create(store, launch_id, lock)

        def publish(store: CtrlFiles, record: ControllerRecord, lock: CtrlLock) -> None:
            write(store, record, lock)
            if (isinstance(record, (CtrlIntent, CtrlState))
                    and record.launch_id != old.state.launch_id
                    and ((isinstance(record, CtrlIntent) and boundary == 'after-intent')
                         or (isinstance(record, CtrlState) and boundary == 'after-state'))):
                raise failure

        # When interruption follows physical old exit, no rollback or implicit continuation runs.
        with (patch.object(CtrlFiles, 'create_launch', directory),
              patch.object(CtrlFiles, 'write', publish),
              pytest.raises(asyncio.CancelledError) as raised):
            asyncio.run(ManagedReload(files, processes).reload(ReloadRequest()))
        assert raised.value is failure
        count = launches(files)
        # Then reopened recovery and wait only reconcile the recorded physical evidence.
        with (open_ctrl_files(tmp_path) as reopened,
              patch('relay_engine.infrastructure.ctrl_process.CtrlProcesses.spawn',
                    side_effect=AssertionError('replay')),
              patch('signal.pidfd_send_signal', side_effect=AssertionError('recovery signal'))):
            reconciled = asyncio.run(ManagedRecovery(reopened).recover())
            waited = asyncio.run(ManagedStop(reopened).wait(wait_seconds=0.1))
        assert reconciled.stopped and waited.stopped
        assert launches(files) == count


def test_blocks_other_console_when_reload_holds_transaction_lock(tmp_path: Path) -> None:
    # Given reload has stopped Runtime but a real finalizer still owns its reservation.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        async def scenario() -> None:
            operation = asyncio.create_task(ManagedReload(files, gate.starter.processes).reload(
                ReloadRequest(wait_seconds=15),
            ))
            try:
                assert await asyncio.to_thread(gate.channel.recv, 1) == b'F'
                # When independent controllers compete for start and reload admission.
                for contender in (
                    ManagedStart(files).start(StartRequest(gate.request.config_path)),
                    ManagedReload(files).reload(ReloadRequest()),
                ):
                    with pytest.raises(CtrlError) as raised:
                        await contender
                    assert raised.value.category == 'lock'
                assert launches(files) == {gate.result.state.launch_id}
            finally:
                gate.channel.sendall(b'X')
                result = await operation
                if result.replacement is not None:
                    stopped = await ManagedStop(files, gate.starter.processes).stop(wait_seconds=15)
                    assert stopped.stopped
            # Then one distinct replacement becomes ready only after old physical exit.
            assert result.ready and result.previous.exit == ProcessExit(0)
        asyncio.run(scenario())
