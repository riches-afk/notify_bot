import fcntl
import os
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.domain.ctrl_repair import (
    DatabaseDirectory,
    DirectoryBinding,
    RepairRequest,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.runtime_status import FileIdentity
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_repair import inspect_repair


@pytest.mark.parametrize('entry', ['controller.lock', 'history.lock', 'launches'])
def test_refuses_reconstruction_when_initialized_tree_lost_required_entry(
    tmp_path: Path, entry: str,
) -> None:
    # Given prior state and a lost stable lock or launch directory.
    with open_ctrl_files(tmp_path, create=True):
        pass
    root = tmp_path / 'runtime/notify_bot_ctrl'
    (root / 'state.json').write_bytes(b'known history')
    target = root / entry
    if target.is_dir():
        target.rmdir()
    else:
        target.unlink()
    # When inspecting; Then no missing entry is reconstructed.
    with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path):
        pytest.fail('lost state reconstructed')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'path_missing'
    assert not target.exists()


@pytest.mark.parametrize('kind,code', [
    ('symlink', 'path_symlink'), ('hardlink', 'path_hardlinked'),
    ('directory', 'path_type_mismatch'), ('fifo', 'path_type_mismatch'),
])
def test_refuses_file_repair_when_provenance_is_unsafe(
    tmp_path: Path, kind: Literal['symlink', 'hardlink', 'directory', 'fifo'], code: str,
) -> None:
    # Given an unsafe eligible file and an unrelated canary.
    with open_ctrl_files(tmp_path, create=True):
        pass
    target = tmp_path / 'runtime/notify_bot_ctrl/settings.json'
    canary = tmp_path / 'canary'
    canary.write_bytes(b'untouched')
    canary.chmod(0o644)
    match kind:
        case 'symlink':
            target.symlink_to(canary)
        case 'hardlink':
            os.link(canary, target)
        case 'directory':
            target.mkdir()
        case 'fifo':
            os.mkfifo(target)
        case unreachable:
            assert_never(unreachable)
    # When inspecting; Then it refuses before any chmod or publication.
    with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path):
        pytest.fail('unsafe file accepted')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == code
    assert (canary.read_bytes(), canary.stat().st_mode & 0o777) == (b'untouched', 0o644)


def test_refuses_owner_repair_when_effective_uid_differs(tmp_path: Path) -> None:
    # Given a workspace owned by another effective UID.
    # When inspecting; Then ownership is refused without chown/escalation.
    with (patch('os.geteuid', return_value=os.geteuid() + 1),
          pytest.raises(CtrlError) as raised, inspect_repair(tmp_path)):
        pytest.fail('foreign owner accepted')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'path_owner_mismatch'
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('lock', ['controller.lock', 'foreground.lock', 'history.lock',
                                 'launches/launch-1/reservation.lock'])
def test_refuses_repair_when_existing_admission_is_busy(tmp_path: Path, lock: str) -> None:
    # Given an active stable admission inode, independent of mode mismatch.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as owner:
        assert isinstance(owner, CtrlLock)
        files.create_launch('launch-1', owner)
    root = tmp_path / 'runtime/notify_bot_ctrl'
    (root / 'foreground.lock').touch(mode=0o600)
    root.chmod(0o755)
    with (root / lock).open('rb') as active:
        fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # When inspecting; Then busy is a concrete safe OS diagnostic.
        with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path):
            pytest.fail('active operation accepted')
    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.operation, raised.value.diagnostic.os_cause) == ('lock', 'busy')
    assert root.stat().st_mode & 0o777 == 0o755


@pytest.mark.parametrize('change', ['parent', 'mode', 'content', 'link', 'occupied'])
def test_refuses_stale_plan_when_observed_filesystem_changes(
    tmp_path: Path, change: Literal['parent', 'mode', 'content', 'link', 'occupied'],
) -> None:
    # Given pinned existing storage and one explicit missing directory.
    with open_ctrl_files(tmp_path, create=True):
        pass
    root = tmp_path / 'runtime/notify_bot_ctrl'
    settings = root / 'settings.json'
    settings.write_bytes(b'old')
    settings.chmod(0o644)
    request = RepairRequest(database=DatabaseDirectory(path='data'))
    with inspect_repair(tmp_path, request) as plan:
        match change:
            case 'parent':
                root.rename(root.with_name('retired'))
                root.mkdir(mode=0o700)
            case 'mode':
                settings.chmod(0o600)
            case 'content':
                settings.write_bytes(b'new')
            case 'link':
                os.link(settings, tmp_path / 'alias')
            case 'occupied':
                (tmp_path / 'data').mkdir(mode=0o700)
            case unreachable:
                assert_never(unreachable)
        # When applying; Then no originally planned chmod is performed.
        result = plan.apply()
    assert result.diagnostic is not None
    assert result.diagnostic.code == 'path_changed'
    assert result.completed == ()
    if change != 'mode':
        original = tmp_path / ('runtime/retired' if change == 'parent'
                               else 'runtime/notify_bot_ctrl') / 'settings.json'
        assert original.stat().st_mode & 0o777 == 0o644


def test_refuses_bootstrap_when_empty_root_gains_an_entry(tmp_path: Path) -> None:
    # Given an exactly empty existing controller root at inspection.
    root = tmp_path / 'runtime/notify_bot_ctrl'
    root.parent.mkdir(mode=0o700)
    root.mkdir(mode=0o700)
    with inspect_repair(tmp_path) as plan:
        (root / 'unexpected').write_bytes(b'preserve')
        # When applying; Then the root is no longer first use and no lock is created.
        result = plan.apply()
    assert result.diagnostic is not None
    assert result.diagnostic.code == 'path_changed'
    assert sorted(path.name for path in root.iterdir()) == ['unexpected']


@pytest.mark.parametrize('history', [False, True])
def test_refuses_missing_database_parent_when_binding_or_history_is_known(
    tmp_path: Path, history: bool,
) -> None:
    # Given authoritative evidence that a directory already belonged to durable work.
    request = RepairRequest(database=DatabaseDirectory(
        path='lost', history_known=history,
        bound_identity=None if history else FileIdentity(1, 2)))
    # When inspecting; Then it cannot be reclassified as first use.
    with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path, request):
        pytest.fail('lost database parent reconstructed')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'path_missing'
    assert list(tmp_path.iterdir()) == []


def test_refuses_known_lost_directory_when_root_would_otherwise_be_first_use(
    tmp_path: Path,
) -> None:
    # Given a retained directory identity from an earlier admission.
    request = RepairRequest(bindings=(DirectoryBinding(
        path='runtime/notify_bot_ctrl', identity=FileIdentity(1, 2)),))
    # When inspecting; Then no directory or lock is reconstructed.
    with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path, request):
        pytest.fail('lost binding reconstructed')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'path_missing'
    assert list(tmp_path.iterdir()) == []
