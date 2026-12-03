import fcntl
import os
from pathlib import Path
from stat import S_IMODE

import pytest

from relay_engine.domain.ctrl_repair import (
    DatabaseDirectory,
    MatrixDirectory,
    RepairRequest,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_repair import inspect_repair


def test_leaves_filesystem_unchanged_when_caller_declines(tmp_path: Path) -> None:
    # Given a workspace without runtime storage.
    # When inspecting and declining the proposed initialization.
    with inspect_repair(tmp_path) as plan:
        paths = tuple((action.operation, action.path) for action in plan.preview.actions)
    # Then inspection made no entries and the preview names every intended mutation.
    assert list(tmp_path.iterdir()) == []
    assert paths == (
        ('mkdir', 'runtime'), ('mkdir', 'runtime/notify_bot_ctrl'),
        ('create_lock', 'runtime/notify_bot_ctrl/controller.lock'),
        ('create_lock', 'runtime/notify_bot_ctrl/history.lock'),
        ('mkdir', 'runtime/notify_bot_ctrl/launches'),
    )


@pytest.mark.parametrize('empty_root', [False, True])
def test_initializes_first_use_when_root_is_absent_or_exactly_empty(
    tmp_path: Path, empty_root: bool,
) -> None:
    # Given absent storage or an explicitly precreated empty private root.
    root = tmp_path / 'runtime/notify_bot_ctrl'
    if empty_root:
        root.parent.mkdir(mode=0o700)
        root.mkdir(mode=0o700)
    # When the caller accepts the pinned first-use plan.
    with inspect_repair(tmp_path) as plan:
        assert plan.preview.first_use_initialization
        result = plan.apply()
        # Then exclusive admission is retained throughout the context.
        with ((root / 'controller.lock').open('rb') as competitor,
              pytest.raises(BlockingIOError)):
            fcntl.flock(competitor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert result.diagnostic is None
    assert result.completed == plan.preview.actions
    assert {path.name: S_IMODE(path.stat().st_mode) for path in root.iterdir()} == {
        'controller.lock': 0o600, 'history.lock': 0o600, 'launches': 0o700,
    }
    with open_ctrl_files(tmp_path):
        assert not (root / 'state.json').exists()


def test_repairs_modes_in_place_when_existing_controller_is_idle(tmp_path: Path) -> None:
    # Given an initialized controller with overly public owned files/directories.
    with open_ctrl_files(tmp_path, create=True):
        pass
    root = tmp_path / 'runtime/notify_bot_ctrl'
    settings = root / 'settings.json'
    settings.write_bytes(b'preserved bytes')
    paths = (root.parent, root, root / 'launches', root / 'controller.lock',
             root / 'history.lock', settings)
    before = {path: (path.stat().st_dev, path.stat().st_ino) for path in paths}
    for path in paths:
        path.chmod(0o755 if path.is_dir() else 0o644)
    # When applying the exact preview.
    with inspect_repair(tmp_path) as plan:
        evidence = {item.path: item for item in plan.preview.observations}
        result = plan.apply()
    # Then every target keeps its inode and contents, with concrete ownership evidence.
    assert result.diagnostic is None
    assert all(before[path] == (path.stat().st_dev, path.stat().st_ino) for path in paths)
    assert all(S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
               for path in paths)
    assert settings.read_bytes() == b'preserved bytes'
    observed = evidence['runtime/notify_bot_ctrl/settings.json'].evidence
    assert observed is not None
    assert (observed.uid, observed.kind, observed.mode, observed.links) == (
        os.geteuid(), 'regular', 0o644, 1)
    assert (observed.identity.device, observed.identity.inode) == before[settings]


def test_creates_exact_prerequisites_when_database_is_unbound(tmp_path: Path) -> None:
    # Given a configured parent with an exact missing prerequisite chain.
    request = RepairRequest(database=DatabaseDirectory(path='data/local/inbox'))
    # When accepting the combined initialization and database-directory plan.
    with inspect_repair(tmp_path, request) as plan:
        result = plan.apply()
    # Then only the requested directories are prepared; no database/sidecar is invented.
    assert result.diagnostic is None
    assert list((tmp_path / 'data/local/inbox').iterdir()) == []
    assert all(S_IMODE((tmp_path / path).stat().st_mode) == 0o700
               for path in ('data', 'data/local', 'data/local/inbox'))


@pytest.mark.parametrize('authorized,registered', [(False, ()), (True, ('matrix-1',)),
                                                 (True, None)])
def test_refuses_matrix_creation_when_structural_authorization_is_missing(
    tmp_path: Path, authorized: bool, registered: tuple[str, ...] | None,
) -> None:
    # Given no proof that a missing Matrix root is first use.
    request = RepairRequest(matrix=MatrixDirectory(
        path='runtime/matrix', first_use_authorized=authorized, registered_clients=registered))
    # When inspecting; Then no files are created and the refusal is typed.
    with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path, request):
        pytest.fail('unsafe Matrix initialization accepted')
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == 'path_missing'
    assert list(tmp_path.iterdir()) == []


def test_creates_only_matrix_root_when_caller_proves_first_use(tmp_path: Path) -> None:
    # Given explicit authorization and an empty structural client inventory.
    request = RepairRequest(matrix=MatrixDirectory(
        path='runtime/matrix', first_use_authorized=True, registered_clients=()))
    # When applying; Then no credentials, crypto directories, gates or lifecycle are made.
    with inspect_repair(tmp_path, request) as plan:
        result = plan.apply()
    assert result.diagnostic is None
    assert list((tmp_path / 'runtime/matrix').iterdir()) == []
