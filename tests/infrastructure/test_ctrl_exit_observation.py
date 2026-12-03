import errno
import os
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import mock_open, patch

import pytest

from relay_engine.contracts.ctrl_process import ProcessError, ProcessExit
from relay_engine.domain.ctrl_diagnostics import normalize_os_cause
from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure import ctrl_pidfd
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from relay_engine.infrastructure.runtime_identity import process_identity
from tests.infrastructure.ctrl_process_fixture import running_child


@pytest.mark.parametrize('reaped', [False, True])
@pytest.mark.parametrize('owned', [False, True])
def test_observes_exit_when_original_child_exits_between_controllers(
    tmp_path: Path, reaped: bool, owned: bool,
) -> None:
    # Given a real registered child whose physical exit precedes a fresh observation.
    with running_child(tmp_path) as fixture:
        fixture.channel.sendall(b'X')
        status = os.waitid(os.P_PID, fixture.child.pid, os.WEXITED | os.WNOWAIT)
        assert status is not None and status.si_status == 23
        proc = Path(f'/proc/{fixture.child.pid}')
        assert proc.joinpath('stat').read_bytes().split(b') ')[-1].startswith(b'Z ')
        namespaces = {}
        for name in ('pid', 'time'):
            try:
                namespaces[name] = os.readlink(proc / 'ns' / name)
            except FileNotFoundError:
                namespaces[name] = 'ENOENT'
        descriptor = os.pidfd_open(fixture.child.pid, 0)
        with closing(os.fdopen(descriptor, 'rb', closefd=True)):
            assert ctrl_pidfd.wait_descriptor(descriptor, 0)
        if reaped:
            assert fixture.child.wait(10) == ProcessExit(23)
            with pytest.raises(ProcessLookupError) as absent:
                os.pidfd_open(fixture.child.pid, 0)
            assert absent.value.errno == errno.ESRCH
        observer = fixture.processes if owned else CtrlProcesses(fixture.files)
        print('B1_KERNEL', {'pid': fixture.child.pid, 'zombie_namespaces': namespaces,
                            'reaped': reaped, 'owned': owned})

        # When observing without any signal-capable handle; Then only owned waiters know status.
        with patch('signal.pidfd_send_signal', side_effect=AssertionError('observation signaled')):
            result = observer.observe_exit('launch-1')
        assert result == ProcessExit(23 if owned else None)
        print('B1_EXIT', result)


@pytest.mark.parametrize('failure', [errno.EPERM, errno.EACCES, errno.EIO, errno.ENOSYS])
def test_refuses_exit_when_pidfd_failure_does_not_prove_absence(
    tmp_path: Path, failure: int,
) -> None:
    # Given an exited child, but a denied or unavailable kernel observation.
    with running_child(tmp_path) as fixture:
        fixture.channel.sendall(b'X')
        assert fixture.child.wait(10) == ProcessExit(23)
        # When pidfd_open fails without ESRCH; Then failure is never physical exit evidence.
        with (patch('os.pidfd_open', side_effect=OSError(failure, 'probe denied')),
              pytest.raises(ProcessError) as raised):
            CtrlProcesses(fixture.files).observe_exit('launch-1')
        assert raised.value.category == 'identity'
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None
        assert diagnostic.code == 'process_handle_failed'
        assert diagnostic.os_cause == normalize_os_cause(OSError(failure, ''))
        assert diagnostic.effects.physical_exit is None


@pytest.mark.parametrize('field', ['pid', 'start_ticks', 'boot_id', 'pid_namespace',
                                   'time_namespace', 'effective_uid', 'reservation', 'workspace'])
def test_refuses_exit_when_zombie_registration_identity_is_mismatched(
    tmp_path: Path, field: Literal['pid', 'start_ticks', 'boot_id', 'pid_namespace',
                                 'time_namespace', 'effective_uid', 'reservation', 'workspace'],
) -> None:
    # Given a real zombie, with one independently corrupted registration identity.
    with running_child(tmp_path) as fixture:
        fixture.channel.sendall(b'X')
        assert os.waitid(os.P_PID, fixture.child.pid, os.WEXITED | os.WNOWAIT) is not None
        record = fixture.files.read(CtrlChild, launch_id='launch-1')
        assert record is not None
        match field:
            case 'pid':
                changed = record.model_copy(update={
                    'identity': replace(record.identity, pid=os.getpid()),
                })
            case 'start_ticks':
                changed = record.model_copy(update={
                    'identity': replace(record.identity,
                                        start_ticks=record.identity.start_ticks + 1),
                })
            case 'boot_id':
                changed = record.model_copy(update={
                    'identity': replace(record.identity, boot_id='previous-boot'),
                })
            case 'pid_namespace':
                changed = record.model_copy(update={
                    'identity': replace(record.identity, pid_namespace=record.reservation),
                })
            case 'time_namespace':
                changed = record.model_copy(update={
                    'identity': replace(record.identity, time_namespace=record.reservation),
                })
            case 'effective_uid':
                changed = record.model_copy(update={'effective_uid': record.effective_uid + 1})
            case 'reservation':
                changed = record.model_copy(update={
                    'reservation': replace(record.reservation, inode=record.reservation.inode + 1),
                })
            case 'workspace':
                changed = record.model_copy(update={
                    'workspace': record.workspace.model_copy(
                        update={'identity': record.reservation}),
                })
            case unreachable:
                assert_never(unreachable)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches/launch-1/child.json'
        path.write_text(changed.model_dump_json())
        # When observing damaged evidence; Then no exit or signal capability is fabricated.
        with (patch('signal.pidfd_send_signal', side_effect=AssertionError('signal')),
              pytest.raises((ProcessError, CtrlError))):
            CtrlProcesses(fixture.files).observe_exit('launch-1')


@pytest.mark.parametrize('damage', ['missing', 'replaced', 'symlink', 'hardlink',
                                   'corrupt', 'boot'])
def test_refuses_exit_when_exited_launch_provenance_is_invalid(
    tmp_path: Path,
    damage: Literal['missing', 'replaced', 'symlink', 'hardlink', 'corrupt', 'boot'],
) -> None:
    # Given physical absence but an invalid reservation or durable intent.
    with running_child(tmp_path) as fixture:
        fixture.channel.sendall(b'X')
        assert fixture.child.wait(10) == ProcessExit(23)
        root = tmp_path / 'runtime/notify_bot_ctrl/launches/launch-1'
        path = root / 'reservation.lock'
        match damage:
            case 'corrupt':
                (root / 'intent.json').write_bytes(b'{"version":99}')
            case 'boot':
                intent = fixture.files.read(CtrlIntent, launch_id='launch-1')
                assert intent is not None
                (root / 'intent.json').write_text(
                    intent.model_copy(update={'boot_id': 'previous-boot'}).model_dump_json(),
                )
            case 'missing' | 'replaced' | 'symlink' | 'hardlink':
                retired = root / 'retired.lock'
                path.rename(retired)
                match damage:
                    case 'missing':
                        assert retired.is_file()
                    case 'replaced':
                        path.touch(mode=0o600)
                    case 'symlink':
                        path.symlink_to(retired)
                    case 'hardlink':
                        os.link(retired, path)
                    case unreachable_lock:
                        assert_never(unreachable_lock)
            case unreachable:
                assert_never(unreachable)
        # When observing; Then free/missing/replaced files cannot substitute the original inode.
        with (patch('signal.pidfd_send_signal', side_effect=AssertionError('signal')),
              pytest.raises((ProcessError, CtrlError))):
            CtrlProcesses(fixture.files).observe_exit('launch-1')


def test_refuses_exit_when_live_process_has_a_free_reservation(tmp_path: Path) -> None:
    # Given a free original reservation falsely associated with this live process.
    with running_child(tmp_path) as fixture:
        fixture.channel.sendall(b'X')
        assert fixture.child.wait(10) == ProcessExit(23)
        record = fixture.files.read(CtrlChild, launch_id='launch-1')
        assert record is not None
        path = tmp_path / 'runtime/notify_bot_ctrl/launches/launch-1/child.json'
        path.write_text(record.model_copy(update={'identity': process_identity(os.getpid())})
                        .model_dump_json())
        # When the kernel reports a live PID; Then lock release alone never proves exit.
        with patch('signal.pidfd_send_signal', side_effect=AssertionError('signal')):
            assert CtrlProcesses(fixture.files).observe_exit('launch-1') is None


def test_refuses_absence_when_proc_mount_namespace_cannot_interpret_pid(tmp_path: Path) -> None:
    # Given a reaped child but a proc mount from a different PID namespace.
    with running_child(tmp_path) as fixture:
        fixture.channel.sendall(b'X')
        assert fixture.child.wait(10) == ProcessExit(23)
        # When mount provenance differs; Then ESRCH in that context is never trusted.
        with (patch('pathlib.Path.open', mock_open(read_data=b'NSpid:\t1\t2\n')),
              patch('os.pidfd_open', side_effect=AssertionError('untrusted PID interpretation')),
              pytest.raises(ProcessError)):
            CtrlProcesses(fixture.files).observe_exit('launch-1')


@pytest.mark.parametrize('stage', ['read', 'birth', 'uid'])
def test_refuses_exit_when_zombie_observation_is_untrustworthy(
    tmp_path: Path, stage: Literal['read', 'birth', 'uid'],
) -> None:
    # Given a real zombie whose proc observation fails or reports changed credentials.
    with running_child(tmp_path) as fixture:
        fixture.channel.sendall(b'X')
        assert os.waitid(os.P_PID, fixture.child.pid, os.WEXITED | os.WNOWAIT) is not None
        match stage:
            case 'read':
                failure = patch('pathlib.Path.open',
                                side_effect=PermissionError(errno.EACCES, 'denied'))
            case 'birth':
                failure = patch('relay_engine.infrastructure.ctrl_pidfd.start_ticks',
                                side_effect=RuntimeStateError('identity'))
            case 'uid':
                failure = patch('relay_engine.infrastructure.ctrl_pidfd.effective_uid',
                                return_value=os.geteuid() + 1)
            case unreachable:
                assert_never(unreachable)
        # When observing; Then neither readable pidfd nor free flock hides an identity error.
        with (failure, pytest.raises(ProcessError),
              patch('signal.pidfd_send_signal', side_effect=AssertionError('signal'))):
            CtrlProcesses(fixture.files).observe_exit('launch-1')


def test_refuses_observation_when_registered_reservation_is_still_held(tmp_path: Path) -> None:
    # Given a live registered child still retaining its exact reservation.
    # When using the exit-only API; Then it refuses without acquiring a pidfd or signaling.
    with (running_child(tmp_path) as fixture,
          patch('os.pidfd_open', side_effect=AssertionError('reservation held')),
              patch('signal.pidfd_send_signal', side_effect=AssertionError('signal')),
              pytest.raises(ProcessError)):
        CtrlProcesses(fixture.files).observe_exit('launch-1')
