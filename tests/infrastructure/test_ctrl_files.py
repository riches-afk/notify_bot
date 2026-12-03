import os
import subprocess
import sys
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.domain.ctrl_state import (
    CtrlChild,
    CtrlIntent,
    CtrlSettings,
    CtrlState,
    CtrlStopRequest,
    ReadinessBinding,
)
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.domain.runtime_status import FileIdentity, ProcessIdentity, RuntimeStateError
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_records import MAX_RECORD_BYTES

CHILD = '''
import os, sys
from unittest.mock import patch
from pathlib import Path
from relay_engine.domain.ctrl_state import CtrlSettings
from relay_engine.domain.ctrl_values import CtrlBusy
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
with open_ctrl_files(Path(sys.argv[1])) as files, files.lock() as lock:
    if isinstance(lock, CtrlBusy):
        print(str(lock))
        sys.exit(9)
    if sys.argv[2] == 'interrupt':
        def interrupt(*args, **kwargs):
            print('published successfully', flush=True)
            os._exit(23)
        with patch('relay_engine.infrastructure.ctrl_records.os.replace', interrupt):
            files.write(CtrlSettings(version=2, workspace=files.workspace,
                        start_wait_seconds=99.0), lock)
    else:
        current = files.read(CtrlSettings)
        assert current.start_wait_seconds == 41.0
        files.write(CtrlSettings(version=2, workspace=files.workspace,
                    start_wait_seconds=42.0), lock)
'''


def child(workspace: Path, mode: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, '-c', CHILD, str(workspace), mode],
        env=os.environ | {'PYTHONPATH': str(Path('src').absolute()),
                          'PYTHONDONTWRITEBYTECODE': '1'},
        capture_output=True, timeout=10, check=False,
    )


def test_serializes_writers_when_real_processes_compete(tmp_path: Path) -> None:
    # Given a held controller lock and a committed selection.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        identity = lock.identity
        assert not os.get_inheritable(lock.descriptor)
        files.write(CtrlSettings(version=2, workspace=files.workspace,
                                 start_wait_seconds=41.0), lock)
        # When another interpreter attempts to mutate settings; Then it gets safe busy.
        denied = child(tmp_path, 'write')
        assert (denied.returncode, denied.stdout, denied.stderr) == (
            9, b'controller busy: controller\n', b'')
    # When ownership is released; Then the writer sees the last record and same inode.
    accepted = child(tmp_path, 'write')
    assert (accepted.returncode, accepted.stderr) == (0, b'')
    with open_ctrl_files(tmp_path) as reopened, reopened.lock() as next_lock:
        assert isinstance(next_lock, CtrlLock) and next_lock.identity == identity
        selected = reopened.read(CtrlSettings)
        assert selected is not None and selected.start_wait_seconds == 42.0


def test_keeps_previous_when_publication_process_exits_before_replace(tmp_path: Path) -> None:
    # Given a durable old record.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        expected = CtrlSettings(version=2, workspace=files.workspace)
        files.write(expected, lock)
    # When a writer dies after temp-file fsync while claiming success on stdout.
    result = child(tmp_path, 'interrupt')
    # Then the previous record remains authoritative and dirty temp files aren't records.
    assert (result.returncode, result.stdout, result.stderr) == (
        23, b'published successfully\n', b'')
    with open_ctrl_files(tmp_path) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        assert files.read(CtrlSettings) == expected


@pytest.mark.parametrize('stage', ['file', 'directory'])
def test_reports_uncertainty_when_publication_fsync_fails(tmp_path: Path, stage: str) -> None:
    # Given an established record and a disk failure at one durability boundary.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        old = CtrlSettings(version=2, workspace=files.workspace)
        new = CtrlSettings(version=2, workspace=files.workspace, start_wait_seconds=55.0)
        files.write(old, lock)
        original = os.fsync

        def fail(descriptor: int) -> None:
            mode = os.fstat(descriptor).st_mode
            if (stage == 'file' and S_ISREG(mode)) or (stage == 'directory' and S_ISDIR(mode)):
                raise OSError('CANARY raw disk error')
            original(descriptor)

        # When publication fails; Then no successful durable receipt is returned.
        with (patch('relay_engine.infrastructure.ctrl_records.os.fsync', fail),
              pytest.raises(CtrlError) as raised):
            files.write(new, lock)
        assert str(raised.value) == 'controller operation failed: publication'
        assert files.read(CtrlSettings) == (old if stage == 'file' else new)
        assert sorted(p.name for p in (tmp_path / 'runtime/notify_bot_ctrl').iterdir()) == [
            'controller.lock', 'history.lock', 'launches', 'settings.json']


@pytest.mark.parametrize('raw', [
    b'{', b'[]', b'null', b'{"version":2}',
    b'{"version":2,"version":2,"workspace":'
    b'{"path":"/workspace","identity":{"device":1,"inode":2}}}',
    b'{"version":2,"x":NaN}', b'{"version":2,"x":Infinity}',
    b'[' * 40 + b'0' + b']' * 40, b'\xff', b' ' * (MAX_RECORD_BYTES + 1),
])
def test_rejects_record_when_wire_is_malformed_or_oversized(tmp_path: Path, raw: bytes) -> None:
    # Given private but untrusted persisted bytes.
    with open_ctrl_files(tmp_path, create=True) as files:
        path = tmp_path / 'runtime/notify_bot_ctrl/settings.json'
        path.write_bytes(raw)
        path.chmod(0o600)
        # When decoding; Then corruption is explicit rather than treated as absent.
        with pytest.raises(CtrlError) as raised:
            files.read(CtrlSettings)
        assert raised.value.category == 'record'


@pytest.mark.parametrize('name', ['settings.json', 'controller.lock', 'history.lock'])
@pytest.mark.parametrize('kind', ['mode', 'symlink', 'hardlink', 'fifo', 'directory'])
def test_rejects_entry_when_provenance_is_unsafe(
    tmp_path: Path, name: str, kind: Literal['mode', 'symlink', 'hardlink', 'fifo', 'directory'],
) -> None:
    # Given an unsafe entry, including nonblocking FIFO attacks.
    with open_ctrl_files(tmp_path, create=True):
        pass
    path = tmp_path / 'runtime/notify_bot_ctrl' / name
    path.unlink(missing_ok=True)
    target = tmp_path / 'CANARY'
    target.write_bytes(b'untouched')
    target.chmod(0o600)
    match kind:
        case 'mode':
            path.touch(mode=0o644)
            path.chmod(0o644)
        case 'symlink':
            path.symlink_to(target)
        case 'hardlink':
            os.link(target, path)
        case 'fifo':
            os.mkfifo(path, 0o600)
        case 'directory':
            path.mkdir(mode=0o700)
        case unreachable:
            assert_never(unreachable)
    # When opening/reading; Then refuse without repairing or modifying the target.
    with pytest.raises(CtrlError), open_ctrl_files(tmp_path) as files:
        files.read(CtrlSettings)
    assert target.read_bytes() == b'untouched'


@pytest.mark.parametrize('mode', [0o755, 0o770, 0o1700])
def test_rejects_directory_when_mode_is_not_private(tmp_path: Path, mode: int) -> None:
    # Given controller state with unsafe directory permissions.
    with open_ctrl_files(tmp_path, create=True):
        pass
    (tmp_path / 'runtime/notify_bot_ctrl').chmod(mode)
    # When reopening; Then leave permissions unchanged and refuse.
    with pytest.raises(CtrlError), open_ctrl_files(tmp_path):
        pytest.fail('unsafe directory accepted')


def test_pins_workspace_when_cwd_changes_and_rejects_stale_binding(tmp_path: Path) -> None:
    # Given one pinned workspace and another unrelated workspace.
    with open_ctrl_files(tmp_path, create=True) as files:
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            files.write(CtrlSettings(version=2, workspace=files.workspace), lock)
        other = tmp_path / 'other'
        other.mkdir(mode=0o700)
        with open_ctrl_files(other, create=True) as foreign, foreign.lock() as lock:
            assert isinstance(lock, CtrlLock)
            with pytest.raises(CtrlError):
                foreign.write(CtrlSettings(version=2, workspace=files.workspace), lock)
        with (patch('os.geteuid', return_value=os.geteuid() + 1), pytest.raises(CtrlError)):
            files.read(CtrlSettings)
        with patch('os.getcwd', return_value=str(other)):
            selected = files.read(CtrlSettings)
        assert selected is not None and selected.workspace == files.workspace


def test_rejects_write_when_lock_is_retired_and_keeps_history_independent(tmp_path: Path) -> None:
    # Given independent controller/history locks and a malicious live inode replacement.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        with files.lock('history') as history:
            assert isinstance(history, CtrlLock)
            with files.lock('history') as busy:
                assert busy == CtrlBusy('history')
            with pytest.raises(CtrlError):
                files.write(CtrlSettings(version=2, workspace=files.workspace), history)
        path = tmp_path / 'runtime/notify_bot_ctrl/controller.lock'
        path.rename(path.with_name('retired.lock'))
        path.touch(mode=0o600)
        # When a stale owner tries publication; Then reject the lost lock binding.
        with pytest.raises(CtrlError) as raised:
            files.write(CtrlSettings(version=2, workspace=files.workspace), lock)
        assert raised.value.diagnostic is not None
        assert raised.value.diagnostic.code == 'path_changed'
        assert raised.value.diagnostic.resource.path == 'runtime/notify_bot_ctrl/controller.lock'


def test_creates_stable_reservation_when_launch_is_prepared(tmp_path: Path) -> None:
    # Given a new launch admitted under controller ownership.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as owner:
        assert isinstance(owner, CtrlLock)
        files.create_launch('launch-1', owner)
        # When reserving it; Then expose a noninheritable stable FD and reject recreation.
        with files.lock('reservation', launch_id='launch-1') as reservation:
            assert isinstance(reservation, CtrlLock)
            assert not os.get_inheritable(reservation.descriptor)
            with files.lock('reservation', launch_id='launch-1') as busy:
                assert busy == CtrlBusy('reservation')
            files.write(CtrlStopRequest(version=2, workspace=files.workspace, launch_id='launch-1',
                                        operation_id='stop-1', requested_at_ms=100), owner)
            assert files.read(CtrlStopRequest, launch_id='launch-1') is not None
        with pytest.raises(CtrlError):
            files.create_launch('launch-1', owner)
        with pytest.raises(CtrlError), files.lock('reservation', launch_id='missing'):
            pytest.fail('missing reservation recreated')


@pytest.mark.parametrize('error', [
    ValueError('caller'), OSError('caller'), RuntimeStateError('identity'),
])
def test_preserves_caller_error_when_storage_context_closes(
    tmp_path: Path, error: ValueError | OSError | RuntimeStateError,
) -> None:
    # Given a caller failure unrelated to file acquisition.
    # When unwinding the storage context; Then preserve the original failure identity.
    with (pytest.raises(type(error)) as raised, open_ctrl_files(tmp_path, create=True) as files,
          files.lock()):
        raise error
    assert raised.value is error


@pytest.mark.parametrize('name', ['runtime', 'runtime/notify_bot_ctrl',
                                 'runtime/notify_bot_ctrl/launches'])
def test_rejects_directory_when_component_is_symlinked(tmp_path: Path, name: str) -> None:
    # Given a formerly private directory replaced by a symlink to the same content.
    with open_ctrl_files(tmp_path, create=True):
        pass
    path = tmp_path / name
    retired = path.with_name(path.name + '-retired')
    path.rename(retired)
    path.symlink_to(retired)
    # When reopening; Then even same-owner aliases are rejected.
    with pytest.raises(CtrlError), open_ctrl_files(tmp_path):
        pytest.fail('directory symlink accepted')


def test_roundtrips_launch_records_when_owners_publish_evidence(tmp_path: Path) -> None:
    # Given a prepared controller operation with an independent child reservation.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as owner:
        assert isinstance(owner, CtrlLock)
        files.create_launch('launch-1', owner)
        state = CtrlState(version=2, workspace=files.workspace, launch_id='launch-1',
                          operation_id='op-1', operation='start', phase='interrupted',
                          interrupted_from='registering', updated_at_ms=100)
        intent = CtrlIntent(
            version=2, workspace=files.workspace, launch_id='launch-1', operation_id='op-1',
            mode='detached', cwd=files.workspace.path, interpreter='/usr/bin/python3',
            interpreter_identity=FileIdentity(1, 2), config_path='/workspace/config.yaml',
            config_digest='a' * 64, database_path='/workspace/runtime/relay.db',
            database_parent=FileIdentity(1, 3), database_identity=None,
            boot_id='boot-1', created_at_ms=100)
        with files.lock('reservation', launch_id='launch-1') as reservation:
            assert isinstance(reservation, CtrlLock)
            registered = CtrlChild(
                version=2, workspace=files.workspace, launch_id='launch-1',
                identity=ProcessIdentity('boot-1', 123, 10, FileIdentity(1, 5), FileIdentity(1, 6)),
                effective_uid=os.geteuid(), reservation=reservation.identity,
                status='ready',
                readiness=ReadinessBinding(run_id='run-1', database=FileIdentity(1, 8)),
                registered_at_ms=100)
            # When controller and child publish; Then records remain typed after reopen.
            files.write(state, owner)
            files.write(intent, owner)
            files.write(registered, reservation)
        assert files.read(CtrlState) == state
        assert files.read(CtrlIntent, launch_id='launch-1') == intent
        assert files.read(CtrlChild, launch_id='launch-1') == registered
