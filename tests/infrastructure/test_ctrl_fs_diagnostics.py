import errno
import json
import os
from pathlib import Path
from stat import S_ISDIR
from unittest.mock import patch

import pytest

from relay_engine.domain.ctrl_diagnostics import FilesystemDetail, RecordDetail
from relay_engine.domain.ctrl_state import CtrlSettings
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_fs_diagnostics import display_resource
from relay_engine.infrastructure.ctrl_history import CtrlHistory
from relay_engine.infrastructure.ctrl_logs import open_current_log
from relay_engine.infrastructure.ctrl_records import MAX_RECORD_BYTES
from relay_engine.infrastructure.ctrl_security import private_descriptor
from relay_engine.infrastructure.database_binding import inspect_database_binding
from tests.application.ctrl_start_fixture import prepared_launch


def test_names_required_directory_when_launches_is_missing(tmp_path: Path) -> None:
    # Given a controller whose required launches entry was removed.
    with open_ctrl_files(tmp_path, create=True):
        pass
    (tmp_path / 'runtime/notify_bot_ctrl/launches').rmdir()
    # When reopening storage.
    with pytest.raises(CtrlError) as raised, open_ctrl_files(tmp_path):
        pytest.fail('missing launches accepted')
    # Then the actual missing resource survives acquisition translation.
    diagnostic = raised.value.diagnostic
    assert diagnostic is not None
    assert (diagnostic.code, diagnostic.operation, diagnostic.os_cause) == (
        'path_missing', 'lstat', 'not_found')
    assert diagnostic.resource.model_dump() == {
        'kind': 'launch_directory', 'path': 'runtime/notify_bot_ctrl/launches'}


@pytest.mark.parametrize('attack,code', [
    ('mode', 'path_mode_mismatch'), ('owner', 'path_owner_mismatch'),
    ('symlink', 'path_symlink'), ('hardlink', 'path_hardlinked'),
    ('directory', 'path_type_mismatch'),
])
def test_reports_metadata_when_record_security_is_unsafe(
    tmp_path: Path, attack: str, code: str,
) -> None:
    # Given a private record with one independently unsafe metadata fact.
    with open_ctrl_files(tmp_path, create=True) as files:
        path = tmp_path / 'runtime/notify_bot_ctrl/settings.json'
        path.touch(mode=0o600)
        if attack == 'mode':
            path.chmod(0o644)
        elif attack == 'symlink':
            path.unlink()
            path.symlink_to('CANARY')
        elif attack == 'hardlink':
            os.link(path, path.with_name('alias'))
        elif attack == 'directory':
            path.unlink()
            path.mkdir(mode=0o700)
        original = os.fstat

        def metadata(descriptor: int) -> os.stat_result:
            info = original(descriptor)
            if attack == 'owner' and not S_ISDIR(info.st_mode):
                values = list(info)
                values[4] = os.geteuid() + 1
                return os.stat_result(values)
            return info

        # When reading the real record boundary.
        with patch('os.fstat', metadata), pytest.raises(CtrlError) as raised:
            files.read(CtrlSettings)
        # Then only typed filesystem facts are exposed.
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None and diagnostic.code == code
        assert diagnostic.resource.path == 'runtime/notify_bot_ctrl/settings.json'
        assert isinstance(diagnostic.detail, FilesystemDetail)
        if attack == 'mode':
            assert (diagnostic.detail.expected_mode, diagnostic.detail.actual_mode) == (
                0o600, 0o644)
        if attack == 'owner':
            assert (diagnostic.detail.expected_uid, diagnostic.detail.actual_uid) == (
                os.geteuid(), os.geteuid() + 1)
        if attack == 'hardlink':
            assert diagnostic.detail.link_count == 2
        assert 'CANARY' not in diagnostic.model_dump_json()


@pytest.mark.parametrize('raw,code,version', [
    (b'{"CANARY":', 'record_invalid_json', None),
    (b'{"version":2,"CANARY":"secret"}', 'record_invalid_schema', None),
    (b'{"version":1,"CANARY":"secret"}', 'record_version_unsupported', 1),
    (b'{"version":999999999999999999999}', 'record_version_unsupported', None),
    (b' ' * (MAX_RECORD_BYTES + 1), 'record_too_large', None),
])
def test_reports_safe_record_reason_when_persisted_content_is_invalid(
    tmp_path: Path, raw: bytes, code: str, version: int | None,
) -> None:
    # Given untrusted bytes with secret content and bounded version evidence.
    with open_ctrl_files(tmp_path, create=True) as files:
        path = tmp_path / 'runtime/notify_bot_ctrl/settings.json'
        path.write_bytes(raw)
        path.chmod(0o600)
        # When decoding through the real reader.
        with pytest.raises(CtrlError) as raised:
            files.read(CtrlSettings)
        # Then no content or validation input appears in the diagnostic.
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None and diagnostic.code == code
        assert isinstance(diagnostic.detail, RecordDetail)
        assert diagnostic.detail.observed_version == version
        assert 'CANARY' not in diagnostic.model_dump_json()
        if code == 'record_too_large':
            assert (diagnostic.detail.size_bytes, diagnostic.detail.limit_bytes) == (
                len(raw), MAX_RECORD_BYTES)


@pytest.mark.parametrize('owner', ['record', 'history'])
@pytest.mark.parametrize('boundary,replaced', [
    ('file', False), ('replace', False), ('directory', True),
])
def test_reports_publication_boundary_when_durability_fails(
    tmp_path: Path, owner: str, boundary: str, replaced: bool,
) -> None:
    # Given an established publication and a fault at one exact OS boundary.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        files.write(CtrlSettings(version=2, workspace=files.workspace), lock)
        history = CtrlHistory(files)
        history.append('status')
        original = os.fsync

        def fsync(descriptor: int) -> None:
            directory = S_ISDIR(os.fstat(descriptor).st_mode)
            if (boundary == 'directory' and directory) or (boundary == 'file' and not directory):
                raise OSError(errno.ENOSPC, 'CANARY private disk text')
            original(descriptor)

        def replace(source: str, destination: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
            raise OSError(errno.EIO, 'CANARY private replace text')

        # When the actual record/history writer reaches the injected failure.
        target = patch('os.replace', replace) if boundary == 'replace' else patch('os.fsync', fsync)
        with target, pytest.raises(CtrlError) as raised:
            if owner == 'record':
                files.write(CtrlSettings(version=2, workspace=files.workspace,
                                         start_wait_seconds=55.0), lock)
            else:
                history.append('start')
        # Then replacement and durability are reported independently and honestly.
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None and diagnostic.code == 'record_publication_failed'
        assert diagnostic.operation == ('replace' if boundary == 'replace' else 'fsync')
        effects = diagnostic.effects.model_dump(exclude_none=True)
        assert effects['record_replaced'] is replaced
        assert effects['durability_confirmed'] is False
        assert diagnostic.resource.kind == ('controller_directory' if boundary == 'directory' else (
            'settings_record' if owner == 'record' else 'history_record'))
        assert 'CANARY' not in diagnostic.model_dump_json()


class FalsyError(OSError):
    def __bool__(self) -> bool:
        return False


@pytest.mark.parametrize('owner', ['storage', 'history', 'log'])
def test_preserves_caller_identity_when_acquisition_has_finished(
    tmp_path: Path, owner: str,
) -> None:
    # Given a caller OS failure, independent of acquisition and falsy by design.
    primary = FalsyError(errno.EIO, 'caller')
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id / 'output.log'
        path.touch(mode=0o600)
        context = (files._directory() if owner == 'storage' else (
            CtrlHistory(files)._locked() if owner == 'history' else open_current_log(files)))
        # When the caller raises inside a fully acquired context.
        with pytest.raises(OSError) as raised, context:
            raise primary
        # Then no acquisition catch claims the caller's fault.
        assert raised.value is primary


def test_reports_specific_output_when_log_read_fails(tmp_path: Path) -> None:
    # Given an opened launch log and a private OS error from pread.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        relative = f'runtime/notify_bot_ctrl/launches/{intent.launch_id}/output.log'
        (tmp_path / relative).touch(mode=0o600)
        with open_current_log(files) as log:
            assert log is not None
            # When the actual tail reader fails.
            with patch('os.pread', side_effect=OSError(errno.EIO, 'CANARY')), \
                    pytest.raises(CtrlError) as raised:
                log.tail()
            # Then its specific relative output resource is retained.
            diagnostic = raised.value.diagnostic
            assert diagnostic is not None
            assert (diagnostic.stage, diagnostic.operation, diagnostic.os_cause) == (
                'logs', 'read', 'io_error')
            assert diagnostic.resource.model_dump() == {'kind': 'log_file', 'path': relative}


def test_reports_binding_when_record_workspace_is_foreign(tmp_path: Path) -> None:
    # Given schema-valid settings bound to a different workspace identity.
    with open_ctrl_files(tmp_path, create=True) as files:
        raw = json.loads(CtrlSettings(version=2, workspace=files.workspace).model_dump_json())
        raw['workspace']['identity']['inode'] += 1
        path = tmp_path / 'runtime/notify_bot_ctrl/settings.json'
        path.write_text(json.dumps(raw))
        path.chmod(0o600)
        # When reading it; Then binding provenance is distinct from schema corruption.
        with pytest.raises(CtrlError) as raised:
            files.read(CtrlSettings)
        assert raised.value.diagnostic is not None
        assert raised.value.diagnostic.code == 'record_binding_mismatch'


@pytest.mark.parametrize('primary', [
    None, OSError(errno.EIO, 'caller'), FalsyError(errno.EIO, 'caller'),
])
def test_preserves_primary_when_descriptor_cleanup_fails(
    tmp_path: Path, primary: OSError | None,
) -> None:
    # Given a pinned descriptor and a close fault after the real close releases it.
    cleanup = OSError(errno.EIO, 'CANARY cleanup')
    with open_ctrl_files(tmp_path, create=True) as files, files._directory() as directory:
        close = os.close

        def fail(descriptor: int) -> None:
            close(descriptor)
            raise cleanup

        # When cleanup runs inside an unrelated exception handler.
        try:
            raise ValueError('unrelated')
        except ValueError:
            with patch('os.close', fail), pytest.raises((CtrlError, OSError)) as raised, \
                    private_descriptor(directory, 'controller.lock'):
                if primary is not None:
                    raise primary from None
        # Then normal cleanup faults surface, while a primary retains its identity.
        if primary is not None:
            assert raised.value is primary
        else:
            assert isinstance(raised.value, CtrlError)
            diagnostic = raised.value.diagnostic
            assert diagnostic is not None
            assert (diagnostic.code, diagnostic.operation, diagnostic.os_cause) == (
                'filesystem_failed', 'close', 'io_error')
            assert diagnostic.resource.model_dump() == {
                'kind': 'lock_file', 'path': 'runtime/notify_bot_ctrl/controller.lock'}
            assert 'CANARY' not in diagnostic.model_dump_json()


@pytest.mark.parametrize('owner', ['record', 'history'])
def test_keeps_read_failure_when_optional_record_was_opened(tmp_path: Path, owner: str) -> None:
    # Given an existing optional record and ENOENT from reading its acquired descriptor.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        files.write(CtrlSettings(version=2, workspace=files.workspace), lock)
        history = CtrlHistory(files)
        history.append('status')
        # When the read fails after acquisition.
        with patch('os.read', side_effect=FileNotFoundError(errno.ENOENT, 'CANARY')), \
                pytest.raises(CtrlError) as raised:
            files.read(CtrlSettings) if owner == 'record' else history.read()
        # Then it is a read failure rather than absent optional state.
        assert raised.value.diagnostic is not None
        assert raised.value.diagnostic.operation == 'read'


@pytest.mark.parametrize('path', ['/external/CANARY', '../CANARY', 'x@CANARY', 'x' * 513])
def test_omits_path_when_display_reference_is_unsafe(path: str) -> None:
    # Given a path outside the diagnostic display contract.
    # When constructing resource context; Then its role survives without rejecting the operation.
    assert display_resource('database', path).model_dump() == {'kind': 'database', 'path': None}


@pytest.mark.parametrize('name,path', [('db.sqlite', 'db.sqlite'), ('CANARY@db', None)])
def test_preserves_binding_category_when_database_mode_is_unsafe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, path: str | None,
) -> None:
    # Given a local database with unsafe mode and a potentially undisplayable name.
    monkeypatch.chdir(tmp_path)
    database = tmp_path / name
    database.touch(mode=0o666)
    database.chmod(0o666)
    # When inspecting its binding; Then preserve category, metadata and safe relative context.
    with pytest.raises(CtrlError) as raised:
        inspect_database_binding(database)
    assert raised.value.category == 'binding'
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'path_mode_mismatch'
    assert raised.value.diagnostic.resource.model_dump() == {'kind': 'database', 'path': path}


def test_distinguishes_lock_failure_when_os_error_is_not_busy(tmp_path: Path) -> None:
    # Given an OS lock failure distinct from a competing owner.
    with open_ctrl_files(tmp_path, create=True) as files:
        # When flock fails; Then report the actual operation instead of returning busy.
        with patch('fcntl.flock', side_effect=OSError(errno.EIO, 'CANARY')), \
                pytest.raises(CtrlError) as raised, files.lock():
            pytest.fail('lock failure accepted')
        assert raised.value.category == 'lock'
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None
        assert (diagnostic.code, diagnostic.operation, diagnostic.os_cause) == (
            'filesystem_failed', 'lock', 'io_error')
