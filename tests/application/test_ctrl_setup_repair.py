import errno
import fcntl
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_commands import ControllerCommands
from relay_engine.cli_ctrl import main
from relay_engine.domain.ctrl_commands import Command
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_fs_diagnostics import ctrl_resource, filesystem_error


class TerminalOutput(StringIO):
    def isatty(self) -> bool:
        return True


class Consent:
    def __init__(self, before_answer: Callable[[], None] = lambda: None) -> None:
        self.before_answer = before_answer

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        self.before_answer()
        return 'y\n'


def test_dispatches_once_after_cleanup_when_repair_succeeds(tmp_path: Path) -> None:
    # Given missing storage and a dispatcher that checks real lock admission.
    calls: list[tuple[str, ...]] = []
    execute = ControllerCommands.execute

    def dispatch(commands: ControllerCommands, command: Command, words: tuple[str, ...]) -> int:
        with commands.files.lock() as lock:
            assert isinstance(lock, CtrlLock)
        calls.append(words)
        return execute(commands, command, words)

    errors = TerminalOutput()
    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
          patch.object(ControllerCommands, 'execute', dispatch)):
        # When the original safe settings command requires initial storage repair.
        result = main(('--workspace', str(tmp_path), 'settings', 'show'))
    # Then cleanup released repair admission before exactly one original dispatch.
    assert result == 0
    assert calls == [('settings', 'show')]
    assert errors.getvalue().count('"result": "failed"') == 1


def test_reports_completed_prefix_without_dispatch_when_apply_fails(tmp_path: Path) -> None:
    # Given two mode changes where the second descriptor chmod fails.
    with open_ctrl_files(tmp_path, create=True):
        pass
    root = tmp_path / 'runtime/notify_bot_ctrl'
    lock = root / 'controller.lock'
    root.chmod(0o755)
    lock.chmod(0o644)
    original = os.fchmod

    def fail(descriptor: int, mode: int) -> None:
        if os.fstat(descriptor).st_ino == lock.stat().st_ino:
            raise OSError(errno.EROFS, 'CANARY raw chmod')
        original(descriptor, mode)

    errors = TerminalOutput()
    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
          patch('os.fchmod', fail), patch.object(ControllerCommands, 'execute') as dispatch):
        # When exact consent applies the real executor's ordered plan.
        result = main(('--workspace', str(tmp_path), 'settings', 'show'))
    # Then the receipt retains the actual completed prefix and never rolls it back or dispatches.
    assert result == 1
    dispatch.assert_not_called()
    receipt = json.loads(errors.getvalue().splitlines()[-1])
    assert receipt['repair'] == 'failed'
    assert [(item['operation'], item['path']) for item in receipt['completed']] == [
        ('chmod', 'runtime/notify_bot_ctrl'),
    ]
    assert receipt['diagnostic']['os_cause'] == 'read_only'
    assert root.stat().st_mode & 0o777 == 0o700
    assert lock.stat().st_mode & 0o777 == 0o644
    assert 'CANARY' not in errors.getvalue()


def test_blocks_continuation_when_repair_cleanup_fails(tmp_path: Path) -> None:
    # Given successful filesystem actions followed by an actual close reporting failure.
    original = os.close
    enabled = False

    def enable() -> None:
        nonlocal enabled
        enabled = True

    def fail(descriptor: int) -> None:
        original(descriptor)
        if enabled:
            raise OSError(errno.EIO, 'CANARY raw cleanup')

    errors = TerminalOutput()
    with (patch('sys.stdin', Consent(enable)), patch('sys.stderr', errors),
          patch.object(ControllerCommands, 'execute') as dispatch,
          patch('relay_engine.infrastructure.ctrl_repair_pins.os.close', fail)):
        # When cleanup runs after applying the whole repair plan.
        result = main(('--workspace', str(tmp_path), 'settings', 'show'))
    # Then completed work is reported, but controller dispatch never begins.
    assert result == 1
    dispatch.assert_not_called()
    receipt = json.loads(errors.getvalue().splitlines()[-1])
    assert receipt['repair'] == 'failed'
    assert receipt['diagnostic']['operation'] == 'close'
    assert receipt['completed'][-1]['path'] == 'runtime/notify_bot_ctrl/launches'
    assert 'CANARY' not in errors.getvalue()


def test_refuses_changed_identity_when_tree_is_replaced_during_consent(tmp_path: Path) -> None:
    # Given an empty controller root pinned by inspection before consent.
    root = tmp_path / 'runtime/notify_bot_ctrl'
    root.parent.mkdir(mode=0o700)
    root.mkdir(mode=0o700)

    def replace_root() -> None:
        root.rename(root.with_name('previous'))
        root.mkdir(mode=0o700)

    errors = TerminalOutput()
    with (patch('sys.stdin', Consent(replace_root)), patch('sys.stderr', errors),
          patch.object(ControllerCommands, 'execute') as dispatch):
        # When a different inode appears at the previewed root before apply.
        result = main(('--workspace', str(tmp_path), 'settings', 'show'))
    # Then the executor reports the identity change and no mutation or dispatch occurs.
    assert result == 1
    dispatch.assert_not_called()
    receipt = json.loads(errors.getvalue().splitlines()[-1])
    assert receipt['completed'] == []
    assert receipt['diagnostic']['code'] == 'path_changed'
    assert list(root.iterdir()) == []


@pytest.mark.parametrize('words', [('start', '--wait-seconds', 'secret'),
                                  ('db', 'backup'), ('config', 'use'),
                                  ('exit', '--wait-seconds', '2'),
                                  ('settings', 'show', '--unknown', 'CANARY')])
def test_rejects_syntax_before_repair_when_storage_is_absent(
    tmp_path: Path, words: tuple[str, ...],
) -> None:
    # Given invalid command arguments and no controller storage.
    errors = TerminalOutput()
    with patch('sys.stdin', Consent()), patch('sys.stderr', errors):
        # When validating the original command before acquiring mutable controller files.
        result = main(('--workspace', str(tmp_path), *words))
    # Then only safe usage appears, and no repair is offered or applied.
    assert result == 2
    assert 'repair_preview' not in errors.getvalue()
    assert 'CANARY' not in errors.getvalue()
    assert not (tmp_path / 'runtime').exists()


def test_does_not_retry_when_dispatch_raises_eligible_looking_error(tmp_path: Path) -> None:
    # Given acquired controller files and an effect-path error resembling missing setup.
    with open_ctrl_files(tmp_path, create=True):
        pass
    error = filesystem_error(ctrl_resource('launches'), 'open',
                             error=FileNotFoundError(errno.ENOENT, 'CANARY'))
    errors = TerminalOutput()
    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
          patch.object(ControllerCommands, 'execute', side_effect=error) as dispatch):
        # When dispatch fails after acquisition has succeeded.
        result = main(('--workspace', str(tmp_path), 'settings', 'show'))
    # Then only the original command failure is reported, with no repair or replay.
    assert result == 1
    dispatch.assert_called_once()
    assert 'repair_preview' not in errors.getvalue()


def test_refuses_repair_when_stable_lock_is_lost(tmp_path: Path) -> None:
    # Given established storage with a missing stable lock.
    with open_ctrl_files(tmp_path, create=True):
        pass
    root = tmp_path / 'runtime/notify_bot_ctrl'
    (root / 'controller.lock').unlink()
    errors = TerminalOutput()
    with patch('sys.stdin', Consent()), patch('sys.stderr', errors):
        # When the opener diagnoses the missing lock.
        result = main(('--workspace', str(tmp_path), 'settings', 'show'))
    # Then inspection refuses initialization and does not replace the lock.
    assert result == 1
    assert 'repair_preview' not in errors.getvalue()
    assert not (root / 'controller.lock').exists()


def test_refuses_repair_when_established_controller_is_busy(tmp_path: Path) -> None:
    # Given another owner retaining controller admission while modes require repair.
    with open_ctrl_files(tmp_path, create=True):
        pass
    root = tmp_path / 'runtime/notify_bot_ctrl'
    with (root / 'controller.lock').open('rb') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root.chmod(0o755)
        errors = TerminalOutput()
        with patch('sys.stdin', Consent()), patch('sys.stderr', errors):
            # When inspection attempts nonblocking admission.
            result = main(('--workspace', str(tmp_path), 'settings', 'show'))
    # Then no consent is requested and the original modes are preserved.
    assert result == 1
    assert 'repair_preview' not in errors.getvalue()
    assert root.stat().st_mode & 0o777 == 0o755


def test_stops_after_one_reacquisition_when_repaired_storage_cannot_be_opened(
    tmp_path: Path,
) -> None:
    # Given an opener whose first failure is repairable and whose only retry fails.
    attempts = 0
    error = filesystem_error(ctrl_resource('launches'), 'open',
                             error=FileNotFoundError(errno.ENOENT, 'CANARY'))

    @contextmanager
    def acquire(workspace: Path) -> Iterator[CtrlFiles]:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise error
        with open_ctrl_files(workspace) as files:
            yield files

    errors = TerminalOutput()
    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
          patch('relay_engine.application.ctrl_setup.open_ctrl_files', acquire),
          patch.object(ControllerCommands, 'execute') as dispatch):
        # When repair completes but safe acquisition still fails.
        result = main(('--workspace', str(tmp_path), 'settings', 'show'))
    # Then no further retry or dispatch occurs, and the primary failure JSON is not duplicated.
    assert result == 1
    assert attempts == 2
    dispatch.assert_not_called()
    assert errors.getvalue().count('"result": "failed"') == 1
    receipt = json.loads(errors.getvalue().splitlines()[-1])
    assert receipt['repair_continuation'] == 'failed'
    assert receipt['diagnostic']['code'] == 'path_missing'
