import errno
import fcntl
import os
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.domain.ctrl_repair import (
    DatabaseDirectory,
    DirectoryBinding,
    MatrixDirectory,
    RepairRequest,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_repair import inspect_repair
from relay_engine.infrastructure.runtime_files import file_identity


def test_keeps_foreign_entry_when_bootstrap_loses_exclusive_creation_race(tmp_path: Path) -> None:
    # Given an empty pinned root and an occupant arriving immediately before O_EXCL open.
    root = tmp_path / 'runtime/notify_bot_ctrl'
    root.parent.mkdir(mode=0o700)
    root.mkdir(mode=0o700)
    original = os.open

    def occupy(path: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == 'controller.lock' and flags & os.O_CREAT:
            (root / path).write_bytes(b'preserve raced inode')
        return original(path, flags, mode, dir_fd=dir_fd)

    with inspect_repair(tmp_path) as plan, patch('os.open', occupy):
        # When applying; Then exclusive creation refuses without replacing/truncating it.
        result = plan.apply()
    assert result.completed == ()
    assert result.diagnostic is not None
    assert (result.diagnostic.operation, result.diagnostic.os_cause) == ('open', 'already_exists')
    assert (root / 'controller.lock').read_bytes() == b'preserve raced inode'
    assert sorted(path.name for path in root.iterdir()) == ['controller.lock']


@pytest.mark.parametrize('component', ['runtime', 'runtime/notify_bot_ctrl',
                                     'runtime/notify_bot_ctrl/launches'])
def test_refuses_directory_alias_when_component_is_a_symlink(
    tmp_path: Path, component: str,
) -> None:
    # Given a same-owner directory replaced by a symlink to the original inode.
    with open_ctrl_files(tmp_path, create=True):
        pass
    target = tmp_path / component
    retired = target.with_name(target.name + '-retired')
    target.rename(retired)
    target.symlink_to(retired)
    # When inspecting; Then no-follow traversal rejects even an equivalent alias.
    with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path):
        pytest.fail('directory alias accepted')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'path_symlink'


@pytest.mark.parametrize('kind', ['database', 'matrix'])
def test_refuses_configured_parent_repair_when_existing_owner_is_active(
    tmp_path: Path, kind: Literal['database', 'matrix'],
) -> None:
    # Given an existing inbox owner or Matrix root maintenance gate.
    directory = tmp_path / 'storage'
    directory.mkdir(mode=0o755)
    match kind:
        case 'database':
            sidecar = directory / '.relay.db.runtime'
            sidecar.mkdir(mode=0o700)
            gate = sidecar / 'owner.lock'
            request = RepairRequest(database=DatabaseDirectory(path='storage'))
        case 'matrix':
            gate = directory / '.maintenance.lock'
            request = RepairRequest(matrix=MatrixDirectory(path='storage', registered_clients=()))
        case unreachable:
            assert_never(unreachable)
    gate.touch(mode=0o600)
    identity = file_identity(gate.stat())
    with gate.open('rb') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # When inspecting; Then repair does not compete with the active owner.
        with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path, request):
            pytest.fail('active owner accepted')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.os_cause == 'busy'
    assert file_identity(gate.stat()) == identity
    assert directory.stat().st_mode & 0o777 == 0o755


def test_repairs_only_selected_launch_when_explicitly_requested(tmp_path: Path) -> None:
    # Given an idle launch whose directory, reservation and intent need mode repair.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as owner:
        assert isinstance(owner, CtrlLock)
        files.create_launch('launch-1', owner)
    launch = tmp_path / 'runtime/notify_bot_ctrl/launches/launch-1'
    intent = launch / 'intent.json'
    intent.write_bytes(b'unchanged record')
    intent.chmod(0o644)
    (launch / 'reservation.lock').chmod(0o644)
    launch.chmod(0o755)
    unrelated = launch / 'unrelated'
    unrelated.write_bytes(b'keep mode')
    unrelated.chmod(0o644)
    before = {path.name: file_identity(path.stat()) for path in launch.iterdir()}
    request = RepairRequest(launch_ids=('launch-1',))
    # When applying an explicitly selected launch plan; Then no recursive chmod occurs.
    with inspect_repair(tmp_path, request) as plan:
        result = plan.apply()
    assert result.diagnostic is None
    assert {path.name: file_identity(path.stat()) for path in launch.iterdir()} == before
    assert (launch.stat().st_mode & 0o777, intent.stat().st_mode & 0o777,
            (launch / 'reservation.lock').stat().st_mode & 0o777) == (0o700, 0o600, 0o600)
    assert (intent.read_bytes(), unrelated.stat().st_mode & 0o777) == (b'unchanged record', 0o644)


@pytest.mark.parametrize('selected', [False, True])
@pytest.mark.parametrize('present', [False, True])
def test_repairs_existing_output_when_launch_is_selected(
    tmp_path: Path, selected: bool, present: bool,
) -> None:
    # Given an idle launch with an optional existing output file in mode 0644.
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as owner:
        assert isinstance(owner, CtrlLock)
        files.create_launch('launch-1', owner)
    relative = 'runtime/notify_bot_ctrl/launches/launch-1/output.log'
    output = tmp_path / relative
    before = None
    if present:
        output.write_bytes(b'preserved output\n')
        output.chmod(0o644)
        before = file_identity(output.stat())
    request = RepairRequest(launch_ids=('launch-1',) if selected else ())
    # When applying; Then the preview contains only an eligible existing output chmod.
    with inspect_repair(tmp_path, request) as plan:
        assert tuple((action.operation, action.path, action.mode)
                     for action in plan.preview.actions) == (
            (('chmod', relative, 0o600),) if selected and present else ())
        result = plan.apply()
    assert result.diagnostic is None
    assert result.completed == plan.preview.actions
    if present:
        assert file_identity(output.stat()) == before
        assert output.read_bytes() == b'preserved output\n'
        assert output.stat().st_mode & 0o777 == (0o600 if selected else 0o644)
    else:
        assert not output.exists()


def test_keeps_binding_facts_read_only_when_directory_is_not_a_repair_target(
    tmp_path: Path,
) -> None:
    # Given a known crypto-directory binding supplied solely to prohibit reconstruction.
    crypto = tmp_path / 'crypto'
    crypto.mkdir(mode=0o755)
    request = RepairRequest(bindings=(DirectoryBinding(
        path='crypto', identity=file_identity(crypto.stat())),))
    # When inspecting; Then binding facts never authorize an additional chmod action.
    with inspect_repair(tmp_path, request) as plan:
        assert 'crypto' not in {action.path for action in plan.preview.actions}
    assert crypto.stat().st_mode & 0o777 == 0o755


def test_refuses_open_failure_when_mode_mismatch_cannot_be_pinned(tmp_path: Path) -> None:
    # Given a target that cannot be safely opened for descriptor-only repair.
    with open_ctrl_files(tmp_path, create=True):
        pass
    original = os.open

    def deny(path: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == 'notify_bot_ctrl':
            raise OSError(errno.EACCES, 'CANARY raw path')
        return original(path, flags, mode, dir_fd=dir_fd)

    # When inspecting; Then no pathname chmod fallback can run.
    with (patch('os.open', deny), patch('os.chmod', side_effect=AssertionError('fallback')),
          pytest.raises(CtrlError) as raised, inspect_repair(tmp_path)):
        pytest.fail('unopened target accepted')
    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.operation, raised.value.diagnostic.os_cause) == (
        'open', 'permission_denied')


def test_refuses_reappearing_inode_when_open_loses_prior_observation(tmp_path: Path) -> None:
    # Given an inode disappearing during open and a replacement restoring the same name.
    with open_ctrl_files(tmp_path, create=True):
        pass
    settings = tmp_path / 'runtime/notify_bot_ctrl/settings.json'
    settings.write_bytes(b'old inode')
    settings.chmod(0o644)
    original = os.open

    def vanish(path: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == 'settings.json':
            settings.unlink()
            try:
                return original(path, flags, mode, dir_fd=dir_fd)
            finally:
                settings.write_bytes(b'replacement inode')
                settings.chmod(0o644)
        return original(path, flags, mode, dir_fd=dir_fd)

    # When inspecting; Then observed inode loss cannot become an ordinary absent entry.
    with patch('os.open', vanish), pytest.raises(CtrlError) as raised, inspect_repair(tmp_path):
        pytest.fail('observed inode loss treated as first use')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'path_changed'
