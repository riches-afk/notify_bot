import json
import os
import pty
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import pytest

from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_repair import inspect_repair
from tests.application.ctrl_console_fixture import (
    ROOT,
    ConsoleLaunch,
    ConsoleProcess,
    console_process,
    environment,
)


@contextmanager
def repair_process(
    workspace: Path, words: tuple[str, ...] = ('settings', 'show'),
    stream: Literal['terminal', 'stdin', 'stdout', 'stderr'] = 'terminal',
) -> Iterator[ConsoleProcess]:
    master, slave = pty.openpty()
    try:
        with subprocess.Popen(
            (sys.executable, '-m', 'relay_engine.cli_ctrl', '--workspace', str(workspace), *words),
            cwd=ROOT, env=environment(), start_new_session=True,
            stdin=subprocess.PIPE if stream == 'stdin' else slave,
            stdout=subprocess.PIPE if stream == 'stdout' else slave,
            stderr=subprocess.PIPE if stream == 'stderr' else slave,
        ) as process:
            child = ConsoleProcess(process, master)
            try:
                yield child
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        process.wait(timeout=10)
    finally:
        os.close(master)
        os.close(slave)


@pytest.mark.parametrize('existing', [False, True])
@pytest.mark.parametrize('stream', ['terminal', 'stdout'])
def test_previews_and_initializes_when_exact_y_is_entered_on_real_terminal(
    tmp_path: Path, existing: bool, stream: Literal['terminal', 'stdout'],
) -> None:
    # Given fresh storage or an exactly empty controller root, and an independent preview.
    root = tmp_path / 'runtime/notify_bot_ctrl'
    if existing:
        root.parent.mkdir(mode=0o700)
        root.mkdir(mode=0o700)
    with inspect_repair(tmp_path) as plan:
        expected = json.loads(plan.preview.model_dump_json())
    with repair_process(tmp_path, stream=stream) as child:
        # When setup fails, it presents the original error and exact plan before consent.
        preview = child.until(b'Apply this repair? [y/N]: ')
        lines = preview.decode().splitlines()
        original, actual = json.loads(lines[0]), json.loads(lines[1])
        assert original['diagnostic']['code'] == 'path_missing'
        assert actual == {'repair_preview': expected}
        assert expected['first_use_initialization'] is True
        assert list(root.iterdir()) == [] if existing else not root.exists()
        child.send(b'y\r')
        child.until(b'"repair": "completed"')
        assert child.process.wait(timeout=10) == 0
        if stream == 'stdout':
            assert child.process.stdout is not None
            assert json.loads(child.process.stdout.read())['selected_config'] is None
        # Then the original settings command succeeds using the repaired controller files.
        with open_ctrl_files(tmp_path) as files:
            assert files.workspace.path == str(tmp_path)


@pytest.mark.parametrize('answer', [b'Y\r', b'yes\r', b' y\r', b'y \r', b'y\t\r', b'\r',
                                   b'\x04', b'y\x04\x04'])
def test_preserves_absence_when_terminal_answer_is_not_exact_y(
    tmp_path: Path, answer: bytes,
) -> None:
    # Given a real terminal and a missing controller tree.
    with repair_process(tmp_path) as child:
        child.until(b'Apply this repair? [y/N]: ')
        # When the response is anything other than a complete exact lowercase-y line.
        child.send(answer)
        child.until(b'"repair": "declined"')
        # Then the command fails without creating storage or repeating the original JSON.
        assert child.process.wait(timeout=10) == 1
        assert not (tmp_path / 'runtime').exists()
        assert child.raw.count(b'"result": "failed"') == 1


def test_cancels_without_mutation_when_ctrl_c_interrupts_consent(tmp_path: Path) -> None:
    # Given a setup prompt on an actual terminal.
    with repair_process(tmp_path) as child:
        child.until(b'Apply this repair? [y/N]: ')
        # When Ctrl-C reaches the process blocked in direct terminal input.
        child.process.send_signal(signal.SIGINT)
        child.until(b'"repair": "cancelled"')
        # Then retain the original diagnosis once and leave all paths absent.
        assert child.process.wait(timeout=10) == 1
        assert child.raw.count(b'"result": "failed"') == 1
        assert not (tmp_path / 'runtime').exists()


@pytest.mark.parametrize('stream', ['stdin', 'stderr'])
def test_refuses_consent_when_either_required_stream_is_piped(
    tmp_path: Path, stream: Literal['stdin', 'stderr'],
) -> None:
    # Given one terminal stream and one redirected stream; stdout is still a terminal.
    with repair_process(tmp_path, stream=stream) as child:
        # When a piped y attempts to authorize first-use initialization.
        if stream == 'stdin':
            assert child.process.stdin is not None
            child.process.stdin.write(b'y\n')
            child.process.stdin.flush()
        assert child.process.wait(timeout=10) == 1
        # Then setup refuses interaction without using a controlling-terminal fallback.
        assert not (tmp_path / 'runtime').exists()
        if stream == 'stderr':
            assert child.process.stderr is not None
            output = child.process.stderr.read()
            assert b'Apply this repair?' not in output
            assert output.count(b'"result": "failed"') == 1


def test_preserves_lock_inodes_when_private_mode_repair_is_accepted(tmp_path: Path) -> None:
    # Given established storage with public modes on a directory and stable lock.
    with open_ctrl_files(tmp_path, create=True):
        pass
    root = tmp_path / 'runtime/notify_bot_ctrl'
    lock = root / 'controller.lock'
    identity = lock.stat().st_ino
    root.chmod(0o755)
    lock.chmod(0o644)
    with repair_process(tmp_path) as child:
        preview = child.until(b'Apply this repair? [y/N]: ')
        actions = json.loads(preview.decode().splitlines()[1])['repair_preview']['actions']
        assert [(item['operation'], item['path'], item['mode']) for item in actions] == [
            ('chmod', 'runtime/notify_bot_ctrl', 0o700),
            ('chmod', 'runtime/notify_bot_ctrl/controller.lock', 0o600),
        ]
        assert actions[1]['before']['identity']['inode'] == identity
        # When exact y authorizes descriptor-based mode changes.
        child.send(b'y\n')
        child.until(b'"repair": "completed"')
        # Then dispatch succeeds and the stable lock inode survives.
        assert child.process.wait(timeout=10) == 0
        assert lock.stat().st_ino == identity
        assert lock.stat().st_mode & 0o777 == 0o600
        assert root.stat().st_mode & 0o777 == 0o700


def test_continues_console_without_history_consent_when_initial_repair_succeeds(
    tmp_path: Path,
) -> None:
    # Given a new interactive console whose storage does not exist.
    with console_process(ConsoleLaunch(tmp_path)) as child:
        child.until(b'Apply this repair? [y/N]: ')
        # When setup consent precedes the first renderer and subsequent command input.
        child.send(b'y\r')
        child.prompt()
        child.command('settings show', b'"selected_config"')
        assert child.finish() == 0
        # Then only the actual command enters durable REPL history.
        history = (tmp_path / 'runtime/notify_bot_ctrl/history.jsonl').read_text()
        assert 'settings show' in history
        assert '"y"' not in history
