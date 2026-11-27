import os
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.contracts.ctrl_process import ProcessError, ProcessExit
from relay_engine.domain.ctrl_state import CtrlChild
from relay_engine.domain.ctrl_values import CtrlBusy
from relay_engine.infrastructure.ctrl_files import CtrlLock
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from relay_engine.infrastructure.runtime_identity import process_identity
from tests.infrastructure.ctrl_process_fixture import running_child


def test_observes_physical_exit_when_owned_child_holds_reservation(tmp_path: Path) -> None:
    # Given an actual detached child with misleading success/stopped output.
    with running_child(tmp_path) as fixture:
        with fixture.files.lock('reservation', launch_id='launch-1') as busy:
            assert busy == CtrlBusy('reservation')
        with fixture.processes.open('launch-1') as handle:
            # When SIGTERM is delivered by verified pidfd, the fixture holds physical exit.
            assert handle.terminate()
            assert fixture.channel.recv(1) == b'T'
            # Then neither the log nor graceful handler completion implies OS exit.
            assert handle.wait(0.01) is None
            with fixture.files.lock('reservation', launch_id='launch-1') as busy:
                assert busy == CtrlBusy('reservation')
            fixture.channel.sendall(b'X')
            assert handle.wait(10) == ProcessExit(23)
        with fixture.files.lock('reservation', launch_id='launch-1') as released:
            assert isinstance(released, CtrlLock)
        assert fixture.child.wait(0) == ProcessExit(23)
        with pytest.raises(ChildProcessError):
            os.waitpid(fixture.child.pid, os.WNOHANG)


def test_reports_unknown_code_when_controller_has_no_wait_status(tmp_path: Path) -> None:
    # Given a second controller with no wait-status ownership.
    with running_child(tmp_path) as fixture:
        reopened = CtrlProcesses(fixture.files)
        with reopened.open('launch-1') as handle:
            # When the child exits; Then pidfd proves exit, but no exit code is invented.
            fixture.channel.sendall(b'X')
            assert handle.wait(10) == ProcessExit(None)
        assert fixture.child.wait(10) == ProcessExit(23)


@pytest.mark.parametrize('field', [
    'boot_id', 'pid', 'start_ticks', 'pid_namespace', 'time_namespace',
])
@pytest.mark.parametrize('stage', ['before', 'after'])
def test_refuses_signal_when_identity_changes_at_pidfd_open(
    tmp_path: Path, field: str, stage: str,
) -> None:
    # Given a live unrelated local child and deterministic PID-reuse/namespace evidence.
    with running_child(tmp_path) as fixture:
        record = fixture.files.read(CtrlChild, launch_id='launch-1')
        assert record is not None
        expected = record.identity
        changed = {
            'boot_id': replace(expected, boot_id='different-boot'),
            'pid': replace(expected, pid=expected.pid + 1),
            'start_ticks': replace(expected, start_ticks=expected.start_ticks + 1),
            'pid_namespace': replace(expected,
                                     pid_namespace=replace(expected.pid_namespace, inode=0)),
            'time_namespace': replace(expected, time_namespace=replace(expected.time_namespace,
                                                                      inode=0)),
        }[field]
        own = process_identity(os.getpid())
        observations = [own, changed, changed] if stage == 'before' else [own, expected, changed]
        # When identity changes around pidfd acquisition; Then no signal reaches the child.
        with (patch('relay_engine.infrastructure.ctrl_process.process_identity',
                    side_effect=observations),
              patch('signal.pidfd_send_signal') as send,
              pytest.raises(ProcessError) as raised, fixture.processes.open('launch-1') as handle):
            handle.terminate()
        assert raised.value.category == 'identity'
        send.assert_not_called()
        assert fixture.child.wait(0) is None


def test_closes_handle_when_wait_is_interrupted_without_stopping_child(tmp_path: Path) -> None:
    # Given an owned registered child and a retained pidfd.
    with running_child(tmp_path) as fixture:
        # When the controller wait is interrupted; Then exit is not fabricated or forced.
        with (pytest.raises(KeyboardInterrupt), fixture.processes.open('launch-1') as handle,
              patch('selectors.EpollSelector.select', side_effect=KeyboardInterrupt)):
            handle.wait(10)
        assert fixture.child.wait(0) is None
        with pytest.raises(ProcessError) as raised:
            handle.terminate()
        assert raised.value.category == 'handle'


def test_refuses_open_when_registered_child_has_physically_exited(tmp_path: Path) -> None:
    # Given a durable registration whose child was reaped.
    with running_child(tmp_path) as fixture:
        fixture.channel.sendall(b'X')
        assert fixture.child.wait(10) == ProcessExit(23)
        # When reopening stale evidence; Then no signal handle is returned.
        with pytest.raises(ProcessError), fixture.processes.open('launch-1'):
            pytest.fail('stale registration returned a handle')


def test_never_retargets_when_exit_occurs_after_verification(tmp_path: Path) -> None:
    # Given a live verified pidfd retained across the child's exit.
    with running_child(tmp_path) as fixture, fixture.processes.open('launch-1') as handle:
        fixture.channel.sendall(b'X')
        assert handle.wait(10) == ProcessExit(23)
        # When stop is repeated; Then the stable exited handle does not retarget any PID.
        assert handle.terminate() is False


def test_refuses_handle_when_pidfd_reports_exit_during_verification(tmp_path: Path) -> None:
    # Given identity observations that still match while the stable handle reports exit.
    with running_child(tmp_path) as fixture:
        # When pidfd readiness wins the race; Then no signal capability escapes.
        with (patch('relay_engine.infrastructure.ctrl_pidfd.wait_descriptor', return_value=True),
              patch('signal.pidfd_send_signal') as send, pytest.raises(ProcessError) as raised,
              fixture.processes.open('launch-1') as handle):
            handle.terminate()
        assert raised.value.category == 'exited'
        send.assert_not_called()
        assert fixture.child.wait(0) is None


def test_refuses_handle_when_effective_uid_changes_during_verification(tmp_path: Path) -> None:
    # Given matching process identities but a changed effective UID after pidfd_open.
    with running_child(tmp_path) as fixture:
        # When verifying twice; Then changed credentials cannot gain a signal capability.
        with (patch('relay_engine.infrastructure.ctrl_process._effective_uid',
                    side_effect=[os.geteuid(), os.geteuid() + 1]),
              patch('signal.pidfd_send_signal') as send, pytest.raises(ProcessError) as raised,
              fixture.processes.open('launch-1') as handle):
            handle.terminate()
        assert raised.value.category == 'identity'
        send.assert_not_called()


def test_reaps_child_when_no_owned_wait_was_requested(tmp_path: Path) -> None:
    # Given an owned child and an observer that cannot consume its OS wait status.
    with (running_child(tmp_path) as fixture,
          CtrlProcesses(fixture.files).open('launch-1') as orphan):
        fixture.channel.sendall(b'X')
        assert orphan.wait(10) == ProcessExit(None)
        # When periodic owned-child reaping runs; Then the OS wait status is consumed.
        fixture.processes.reap()
        with pytest.raises(ChildProcessError):
            os.waitpid(fixture.child.pid, os.WNOHANG)
        assert fixture.child.wait(0) == ProcessExit(23)
