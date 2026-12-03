import errno
import os
from pathlib import Path
from stat import S_ISDIR
from unittest.mock import patch

import pytest

from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_repair import inspect_repair


class _FalsyPrimaryError(LookupError):
    def __bool__(self) -> bool:
        return False


def test_preserves_completed_changes_when_later_action_fails(tmp_path: Path) -> None:
    # Given a plan whose first action succeeds before exclusive lock creation fails.
    root = tmp_path / 'runtime/notify_bot_ctrl'
    root.parent.mkdir(mode=0o700)
    root.mkdir(mode=0o755)
    original = os.open
    original_close = os.close

    def fail(path: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == 'controller.lock' and flags & os.O_CREAT:
            raise OSError(errno.EROFS, 'CANARY filesystem secret')
        return original(path, flags, mode, dir_fd=dir_fd)

    def fail_close(descriptor: int) -> None:
        original_close(descriptor)
        raise OSError(errno.EIO, 'CANARY cleanup')

    with (patch('os.close', fail_close), inspect_repair(tmp_path) as plan,
          patch('os.open', fail)):
        # When the second action fails; Then the first chmod remains without rollback.
        result = plan.apply()
    assert tuple((action.operation, action.path) for action in result.completed) == (
        ('chmod', 'runtime/notify_bot_ctrl'),)
    assert root.stat().st_mode & 0o777 == 0o700
    assert result.diagnostic is not None
    assert (result.diagnostic.operation, result.diagnostic.os_cause) == ('open', 'read_only')
    assert plan.result is result
    assert plan.cleanup_diagnostic is not None
    assert (plan.cleanup_diagnostic.operation, plan.cleanup_diagnostic.os_cause) == (
        'close', 'io_error')
    assert 'CANARY' not in result.diagnostic.model_dump_json()
    assert list(root.iterdir()) == []


def test_records_mutation_when_durability_sync_fails(tmp_path: Path) -> None:
    # Given first use and a disk failure after mkdir has succeeded.
    def fail(descriptor: int) -> None:
        if S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError(errno.ENOSPC, 'CANARY raw disk failure')

    with inspect_repair(tmp_path) as plan, patch('os.fsync', fail):
        # When syncing the new directory fails; Then receipt reports actual completed work.
        result = plan.apply()
    assert tuple(action.path for action in result.completed) == ('runtime',)
    assert (tmp_path / 'runtime').is_dir()
    assert list((tmp_path / 'runtime').iterdir()) == []
    assert result.diagnostic is not None
    assert (result.diagnostic.operation, result.diagnostic.os_cause) == ('fsync', 'no_space')


def test_reports_read_only_chmod_when_descriptor_operation_fails(tmp_path: Path) -> None:
    # Given a pinned directory whose descriptor chmod is rejected by the filesystem.
    with open_ctrl_files(tmp_path, create=True):
        pass
    root = tmp_path / 'runtime/notify_bot_ctrl'
    root.chmod(0o755)
    with (inspect_repair(tmp_path) as plan,
          patch('os.fchmod', side_effect=OSError(errno.EROFS, 'CANARY chmod')),
          patch('os.chmod', side_effect=AssertionError('path chmod fallback'))):
        # When applying; Then no path-based fallback is attempted.
        result = plan.apply()
    assert result.completed == ()
    assert result.diagnostic is not None
    assert (result.diagnostic.operation, result.diagnostic.os_cause) == ('chmod', 'read_only')
    assert root.stat().st_mode & 0o777 == 0o755


def test_refuses_retry_when_plan_has_already_been_attempted(tmp_path: Path) -> None:
    # Given a consumed successful plan, retained only for caller reporting.
    with inspect_repair(tmp_path) as plan:
        first = plan.apply()
        # When the caller attempts continuation; Then it receives a typed refusal.
        second = plan.apply()
    assert first.diagnostic is None
    assert second.diagnostic is not None
    assert second.diagnostic.code == 'path_changed'
    assert second.completed == ()


def test_refuses_execution_when_plan_context_has_closed(tmp_path: Path) -> None:
    # Given a declined plan whose pins are no longer held.
    with inspect_repair(tmp_path) as plan:
        pass
    # When a retained reference is applied; Then it cannot reopen by pathname.
    result = plan.apply()
    assert result.diagnostic is not None
    assert result.diagnostic.code == 'path_changed'
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('primary', [LookupError('caller primary'),
                                   _FalsyPrimaryError('falsy primary')])
def test_preserves_primary_error_when_descriptor_cleanup_also_fails(
    tmp_path: Path, primary: LookupError,
) -> None:
    # Given an unexpected caller failure and a failing physical descriptor close.
    original = os.close

    def fail(descriptor: int) -> None:
        original(descriptor)
        raise OSError(errno.EIO, 'CANARY cleanup')

    # When unwinding; Then the caller receives the exact original exception instance.
    with pytest.raises(LookupError) as raised, patch('os.close', fail), inspect_repair(tmp_path):
        raise primary
    assert raised.value is primary


def test_reports_cleanup_error_when_no_primary_error_exists(tmp_path: Path) -> None:
    # Given no caller failure and a physical descriptor close failure.
    original = os.close

    def fail(descriptor: int) -> None:
        original(descriptor)
        raise OSError(errno.EIO, 'CANARY cleanup')

    # When closing; Then the OS failure stays typed and contains no raw exception text.
    with pytest.raises(CtrlError) as raised, patch('os.close', fail), inspect_repair(tmp_path):
        pass
    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.operation, raised.value.diagnostic.os_cause) == (
        'close', 'io_error')
    assert 'CANARY' not in str(raised.value)


def test_reports_cleanup_error_when_unrelated_caller_exception_is_handled(tmp_path: Path) -> None:
    # Given a successful repair scope inside an unrelated caller exception handler.
    original = os.close

    def fail(descriptor: int) -> None:
        original(descriptor)
        raise OSError(errno.EIO, 'CANARY cleanup')

    try:
        raise ValueError('handled caller error')
    except ValueError:
        # When descriptor cleanup fails; Then report that scope's typed close failure.
        with (pytest.raises(CtrlError) as raised, patch('os.close', fail),
              inspect_repair(tmp_path) as plan):
            pass
    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.operation, raised.value.diagnostic.os_cause) == (
        'close', 'io_error')
    assert plan.cleanup_diagnostic is raised.value.diagnostic
