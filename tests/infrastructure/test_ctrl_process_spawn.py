import errno
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics_codes import OsCause
from relay_engine.domain.ctrl_state import CtrlChild
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from relay_engine.infrastructure.ctrl_spawn import inherited_reservation
from relay_engine.infrastructure.runtime_identity import process_identity
from tests.infrastructure.ctrl_process_fixture import prepare, running_child


def test_pins_execution_when_cwd_and_pythonpath_are_hostile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given unrelated dirty workspace files and a hostile ambient source import path.
    canary = tmp_path / 'relay_engine'
    canary.mkdir()
    (canary / '__init__.py').write_text('raise RuntimeError("WRONG IMPORT")')
    dirty = tmp_path / 'unrelated.txt'
    dirty.write_text('preserve me')
    root = Path('src').absolute()
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    # When fixed spawning executes a dedicated test fixture at the OS boundary.
    with (patch.dict(os.environ, {'PYTHONPATH': '.', 'PYTHONHOME': '/invalid/CANARY'}),
          running_child(tmp_path) as fixture):
        receipt = fixture.receipt
        # Then actual cwd/session/stdin/import provenance and inherited FDs are correct.
        assert receipt.cwd == str(tmp_path)
        assert receipt.sid == fixture.child.pid
        assert receipt.stdin_eof is True
        assert receipt.reservation_inheritable is False
        assert receipt.import_root == str(root)
        descriptors = receipt.descriptors
        assert not any(name.endswith(('controller.lock', 'history.lock', 'owner.lock'))
                       for name in descriptors)
        assert sum(name.endswith('reservation.lock') for name in descriptors) == 1
        assert dirty.read_text() == 'preserve me'
        assert (canary / '__init__.py').read_text() == 'raise RuntimeError("WRONG IMPORT")'


@pytest.mark.parametrize('api', ['open', 'signal'])
@pytest.mark.parametrize('failure', [
    (errno.ENOSYS, 'unsupported'), (errno.EPERM, 'permission_denied'),
    (errno.EACCES, 'permission_denied'),
])
def test_spawns_nothing_when_pidfd_capability_is_unavailable(
    tmp_path: Path, api: str, failure: tuple[int, OsCause],
) -> None:
    # Given a prepared launch on a host denying one required pidfd syscall.
    target = 'os.pidfd_open' if api == 'open' else 'signal.pidfd_send_signal'
    number, cause = failure
    with open_ctrl_files(tmp_path, create=True) as files:
        prepare(files)
        # When spawn preflights; Then failure is safe and no child can exist.
        with (patch(target, side_effect=OSError(number, 'CANARY raw syscall')),
              patch('subprocess.Popen') as start, pytest.raises(ProcessError) as raised):
            CtrlProcesses(files).spawn('launch-1')
        assert raised.value.category == 'capability'
        assert str(raised.value) == 'controller process failed: capability'
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None
        assert diagnostic.code == 'process_capability_unavailable'
        assert diagnostic.os_cause == cause
        assert 'CANARY' not in diagnostic.model_dump_json()
        start.assert_not_called()


@pytest.mark.parametrize(('failure', 'cause'), [
    (None, 'unknown'), (errno.ENOENT, 'not_found'), (errno.EACCES, 'permission_denied'),
])
def test_releases_parent_reservation_when_spawn_fails(
    tmp_path: Path, failure: int | None, cause: OsCause,
) -> None:
    # Given valid durable intent but an OS exec failure.
    with open_ctrl_files(tmp_path, create=True) as files:
        prepare(files)
        # When exec fails; Then the parent closes its reservation without rewriting evidence.
        with (patch('subprocess.Popen',
                    side_effect=OSError(failure, 'CANARY private exec error')),
              pytest.raises(ProcessError) as raised):
            CtrlProcesses(files).spawn('launch-1')
        assert raised.value.category == 'spawn'
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None
        assert diagnostic.code == 'process_spawn_failed'
        assert diagnostic.operation == 'spawn'
        assert diagnostic.os_cause == cause
        assert 'CANARY' not in diagnostic.model_dump_json()
        with files.lock('reservation', launch_id='launch-1') as reservation:
            assert isinstance(reservation, CtrlLock)
        assert files.read(CtrlChild, launch_id='launch-1') is None


@pytest.mark.parametrize('field', ['effective_uid', 'reservation', 'workspace'])
def test_refuses_open_when_registration_binding_is_foreign(tmp_path: Path, field: str) -> None:
    # Given private metadata with one forged provenance field.
    with running_child(tmp_path) as fixture:
        path = tmp_path / 'runtime/notify_bot_ctrl/launches/launch-1/child.json'
        raw = json.loads(path.read_bytes())
        if field == 'effective_uid':
            raw[field] += 1
        elif field == 'reservation':
            raw[field]['inode'] += 1
        else:
            raw[field]['identity']['inode'] += 1
        path.write_text(json.dumps(raw))
        # When opening it; Then no signal is attempted and the real child remains alive.
        with (patch('signal.pidfd_send_signal') as send,
              pytest.raises((ProcessError, CtrlError)), fixture.processes.open('launch-1')):
            pytest.fail('foreign registration accepted')
        send.assert_not_called()
        assert fixture.child.wait(0) is None


def test_refuses_descriptor_when_it_was_not_inherited_from_held_reservation(tmp_path: Path) -> None:
    # Given an independently opened reservation FD with no inherited lock ownership.
    with open_ctrl_files(tmp_path, create=True) as files:
        prepare(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches/launch-1/reservation.lock'
        # When attempting child registration; Then an unreserved entry cannot enter Runtime.
        with path.open('rb') as stream, pytest.raises((ProcessError, CtrlError)) as raised:
            inherited_reservation(files, 'launch-1', stream.fileno())
        assert isinstance(raised.value, (ProcessError, CtrlError))
        assert raised.value.diagnostic is not None
        assert raised.value.diagnostic.code == 'record_binding_mismatch'
        assert raised.value.diagnostic.resource.kind == 'reservation'


def test_refuses_signal_when_matching_process_does_not_hold_reservation(tmp_path: Path) -> None:
    # Given a valid private registration that incorrectly names another same-UID process.
    with running_child(tmp_path) as fixture:
        path = tmp_path / 'runtime/notify_bot_ctrl/launches/launch-1/child.json'
        record = fixture.files.read(CtrlChild, launch_id='launch-1')
        assert record is not None
        changed = record.model_copy(update={'identity': process_identity(os.getpid())})
        path.write_bytes(changed.model_dump_json().encode())
        # When process identity matches but reservation ownership does not; Then never signal.
        with (patch('signal.pidfd_send_signal') as send, pytest.raises(ProcessError) as raised,
              CtrlProcesses(fixture.files).open('launch-1') as handle):
            handle.terminate()
        assert raised.value.category == 'identity'
        assert raised.value.diagnostic is not None
        assert raised.value.diagnostic.code == 'record_binding_mismatch'
        assert raised.value.diagnostic.resource.kind == 'reservation'
        send.assert_not_called()


@pytest.mark.parametrize('kind', ['missing', 'symlink', 'hardlink'])
def test_refuses_signal_when_reservation_provenance_is_invalid(tmp_path: Path, kind: str) -> None:
    # Given a child still holding its original reservation but a damaged path binding.
    with running_child(tmp_path) as fixture:
        path = tmp_path / 'runtime/notify_bot_ctrl/launches/launch-1/reservation.lock'
        retired = path.with_name('retired.lock')
        path.rename(retired)
        if kind == 'symlink':
            path.symlink_to(retired)
        elif kind == 'hardlink':
            os.link(retired, path)
        # When reopening; Then damage is a typed failure and never treated as a free lock.
        with (patch('signal.pidfd_send_signal') as send, pytest.raises((ProcessError, CtrlError)),
              fixture.processes.open('launch-1') as handle):
            handle.terminate()
        send.assert_not_called()


def test_blocks_duplicate_when_live_child_retains_reservation(tmp_path: Path) -> None:
    # Given a live child after the spawning parent's reservation descriptor closed.
    with running_child(tmp_path) as fixture:
        # When a second spawn is attempted; Then the reservation excludes another child.
        with patch('subprocess.Popen') as start, pytest.raises(CtrlError) as raised:
            fixture.processes.spawn('launch-1')
        assert raised.value.category == 'lock'
        assert raised.value.diagnostic is not None
        assert raised.value.diagnostic.code == 'process_handle_failed'
        assert raised.value.diagnostic.os_cause == 'busy'
        start.assert_not_called()
