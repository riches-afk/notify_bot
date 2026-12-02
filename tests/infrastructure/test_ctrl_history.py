import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.cli_arguments import build_parser
from relay_engine.domain.ctrl_lexing import execution_argv
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_history import MAX_HISTORY_BYTES, CtrlHistory
from relay_engine.infrastructure.ctrl_prompt_history import PromptHistory


def test_filters_memory_and_disk_when_legacy_and_submitted_lines_contain_secrets(
    tmp_path: Path,
) -> None:
    # Given malformed legacy history, a safe line and a secret-bearing versioned line.
    with open_ctrl_files(tmp_path, create=True) as files:
        path = tmp_path / 'runtime/notify_bot_ctrl/history.jsonl'
        path.write_bytes(b'+CANARY\n{broken\n\xff\n' + b'\n'.join(
            json.dumps({'version': 2, 'line': line}).encode()
            for line in ('status', 'status -c CANARY')) + b'\n')
        path.chmod(0o600)
        # When loading actual prompt history and appending an unsafe submission.
        history = PromptHistory(CtrlHistory(files))
        history.append_string('matrix trust --ed25519 CANARY')
        history.append_string('queue list --status retry')
        # Then neither public prompt memory nor persisted bytes retain the secret.
        assert history.get_strings() == ['status', 'queue list --status retry']
        assert 'CANARY' not in repr(vars(history))
        assert b'CANARY' not in path.read_bytes()
        assert PromptHistory(CtrlHistory(files)).get_strings() == history.get_strings()


@pytest.mark.parametrize('line', ['db backup', 'matrix inspect', 'matrix trust'])
@pytest.mark.parametrize('loaded', [False, True])
def test_omits_history_when_real_parser_requires_missing_named_options(
    tmp_path: Path, line: str, loaded: bool,
) -> None:
    # Given the real parser rejects a template despite a valid synthetic config selection.
    config = tmp_path / 'config.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/unused.db}\n')
    with redirect_stderr(StringIO()), pytest.raises(SystemExit) as error:
        build_parser().parse_args([*execution_argv(line), '-c', str(config)])
    assert error.value.code == 2
    with open_ctrl_files(tmp_path, create=True) as files:
        path = tmp_path / 'runtime/notify_bot_ctrl/history.jsonl'
        entries = ('status', line) if loaded else ('status',)
        path.write_text(''.join(json.dumps({'version': 2, 'line': entry}) + '\n'
                                for entry in entries))
        path.chmod(0o600)
        # When actual prompt history loads the old entry or receives a new submission.
        history = PromptHistory(CtrlHistory(files))
        if not loaded:
            history.append_string(line)
        # Then memory, stored records and durable reopen retain only the executable control.
        assert history.get_strings() == ['status']
        assert [json.loads(entry)['line'] for entry in path.read_bytes().splitlines()] == ['status']
        assert PromptHistory(CtrlHistory(files)).get_strings() == ['status']


def test_filters_before_base_memory_when_store_is_observed(tmp_path: Path) -> None:
    # Given observation at the actual memory-to-storage boundary.
    observed: list[tuple[str, ...]] = []

    class ObservedHistory(PromptHistory):
        def store_string(self, string: str) -> None:
            observed.append(tuple(self._loaded_strings))
            super().store_string(string)

    with open_ctrl_files(tmp_path, create=True) as files:
        history = ObservedHistory(CtrlHistory(files))
        # When a canary and a safe control are submitted through public append_string.
        history.append_string('status -c CANARY')
        history.append_string('status')
        # Then the canary never reached even the eager base-class memory insertion.
        assert observed == [('status',)]


def test_scrubs_owned_disk_when_legacy_canary_is_loaded_without_append(tmp_path: Path) -> None:
    # Given legacy/corrupt and versioned canaries before any new submission.
    with open_ctrl_files(tmp_path, create=True) as files:
        path = tmp_path / 'runtime/notify_bot_ctrl/history.jsonl'
        path.write_bytes(b'+CANARY\n{"version":2,"line":"status -c CANARY"}\n'
                         b'{"version":1,"line":"start"}\n'
                         b'{"version":2,"line":"status"}\n')
        path.chmod(0o600)
        # When the actual prompt history loads; Then sanitization already reaches disk.
        history = PromptHistory(CtrlHistory(files))
        assert history.get_strings() == ['status']
        assert b'CANARY' not in path.read_bytes()


def test_keeps_clear_when_another_loaded_console_appends_later(tmp_path: Path) -> None:
    # Given two consoles with a shared admitted entry.
    with open_ctrl_files(tmp_path, create=True) as files:
        first = PromptHistory(CtrlHistory(files))
        first.append_string('status')
        second = PromptHistory(CtrlHistory(files))
        # When one clears and the stale console later appends; Then old entries stay cleared.
        second.clear()
        first.append_string('start')
        assert first.get_strings() == ['start']
        assert second.get_strings() == []
        assert CtrlHistory(files).read() == ('start',)


def test_bounds_memory_and_storage_when_many_lines_are_admitted(tmp_path: Path) -> None:
    # Given more than 200 distinct safe entries.
    with open_ctrl_files(tmp_path, create=True) as files:
        history = PromptHistory(CtrlHistory(files))
        # When each is submitted through public History.append_string.
        for limit in range(1, 212):
            history.append_string(f'queue list --limit {limit}')
        # Then both memory and reopen retain exactly the latest 200 whole entries.
        expected = [f'queue list --limit {limit}' for limit in range(12, 212)]
        assert history.get_strings() == expected
        assert PromptHistory(CtrlHistory(files)).get_strings() == expected
        assert len(history._loaded_strings) <= 200


@pytest.mark.parametrize('line', ['\u3000' * 500 + 'status', '""' * 500 + 'status'])
def test_keeps_bounded_file_readable_when_admitted_lines_expand_during_encoding(
    tmp_path: Path, line: str,
) -> None:
    # Given valid lines below the character cap with larger UTF-8 or JSON encodings.
    with open_ctrl_files(tmp_path, create=True) as files:
        history = PromptHistory(CtrlHistory(files))
        # When a full 200-entry history is published; Then it stays within the readable byte cap.
        for _ in range(200):
            history.append_string(line)
        assert PromptHistory(CtrlHistory(files)).get_strings() == [line] * 200
        assert ((tmp_path / 'runtime/notify_bot_ctrl/history.jsonl').stat().st_size
                <= MAX_HISTORY_BYTES)


def test_clears_memory_and_owned_file_when_other_files_exist(tmp_path: Path) -> None:
    # Given loaded prompt memory, a stable history lock and an unrelated user file.
    with open_ctrl_files(tmp_path, create=True) as files:
        history = PromptHistory(CtrlHistory(files))
        history.append_string('status')
        root = tmp_path / 'runtime/notify_bot_ctrl'
        identity = (root / 'history.lock').stat().st_ino
        unrelated = root / 'user.txt'
        unrelated.write_text('keep')
        # When clearing the actual prompt history.
        history.clear()
        # Then every memory cache and owned history is empty; other files stay intact.
        assert history.get_strings() == []
        assert history._loaded_strings == []
        assert CtrlHistory(files).read() == ()
        assert unrelated.read_text() == 'keep'
        assert (root / 'history.lock').stat().st_ino == identity
        assert (root / 'history.jsonl').stat().st_mode & 0o777 == 0o600


def test_serializes_writers_when_independent_consoles_append(tmp_path: Path) -> None:
    # Given a shared private workspace and independent interpreters.
    with open_ctrl_files(tmp_path, create=True):
        pass
    program = '''
import sys
from pathlib import Path
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_history import CtrlHistory
with open_ctrl_files(Path(sys.argv[1])) as files:
    CtrlHistory(files).append('queue list --limit ' + sys.argv[2])
'''

    def append(number: int) -> int:
        return subprocess.run(
            [sys.executable, '-c', program, str(tmp_path), str(number)],
            env=os.environ | {'PYTHONPATH': str(Path('src').absolute())},
            capture_output=True, check=False, timeout=10,
        ).returncode

    # When writers compete; Then no admitted entry is lost and the lock inode persists.
    root = tmp_path / 'runtime/notify_bot_ctrl'
    inode = (root / 'history.lock').stat().st_ino
    with ThreadPoolExecutor(max_workers=4) as executor:
        assert list(executor.map(append, range(1, 9))) == [0] * 8
    with open_ctrl_files(tmp_path) as files:
        assert set(CtrlHistory(files).read()) == {f'queue list --limit {i}' for i in range(1, 9)}
    assert (root / 'history.lock').stat().st_ino == inode


@pytest.mark.parametrize('attack', ['symlink', 'hardlink', 'mode', 'fifo', 'oversized'])
def test_rejects_storage_when_history_provenance_or_size_is_unsafe(
    tmp_path: Path, attack: str,
) -> None:
    # Given an unsafe history file; T1 owns all path/UID/mode checks.
    with open_ctrl_files(tmp_path, create=True) as files:
        path = tmp_path / 'runtime/notify_bot_ctrl/history.jsonl'
        target = tmp_path / 'user.txt'
        target.write_bytes(b'unchanged')
        target.chmod(0o600)
        if attack == 'symlink':
            path.symlink_to(target)
        elif attack == 'hardlink':
            os.link(target, path)
        elif attack == 'fifo':
            os.mkfifo(path, 0o600)
        else:
            path.touch(mode=0o600)
            if attack == 'mode':
                path.chmod(0o644)
            else:
                with path.open('wb') as stream:
                    stream.truncate(MAX_HISTORY_BYTES + 1)
        # When loading; Then fail without reading/altering the unrelated user file.
        with pytest.raises(CtrlError):
            CtrlHistory(files).read()
        assert target.read_bytes() == b'unchanged'


def test_keeps_last_publication_when_fsync_fails_before_replace(tmp_path: Path) -> None:
    # Given a durable history entry and a failed new publication.
    with open_ctrl_files(tmp_path, create=True) as files:
        store = CtrlHistory(files)
        store.append('status')
        # When file fsync fails; Then the previous whole history remains readable.
        with patch('relay_engine.infrastructure.ctrl_history.os.fsync', side_effect=OSError), \
                pytest.raises(CtrlError):
            store.append('start')
        assert store.read() == ('status',)
