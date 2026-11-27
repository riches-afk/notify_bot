import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from relay_engine.domain.ctrl_lexing import execution_argv
from tests.infrastructure.ctrl_terminal_pty import terminal_process


@pytest.mark.parametrize('columns', [80, 120])
def test_completes_unicode_path_when_real_tab_follows_incomplete_quote(
    tmp_path: Path, columns: int,
) -> None:
    # Given one spaced CJK filename and a real terminal of the supported width.
    filename = 'data file-\u6d4b\u8bd5.yaml'
    (tmp_path / filename).touch()
    with terminal_process(tmp_path, columns=columns) as child:
        child.until(b'notify>')
        # When Tab is pressed in an incomplete quoted path.
        child.send(b'config use "data f\t\r')
        result = child.receipt()
        # Then production completion returns the exact argv after releasing the terminal.
        assert result['line'] is not None
        assert execution_argv(result['line']) == ('config', 'use', filename)
        assert (result['canonical'], result['echo'], result['event_loop']) == (True, True, False)
        child.until(b'HISTORY ')
        assert json.loads(child.until(b'\n')) == []


def test_replaces_suffix_when_tab_is_pressed_mid_token(tmp_path: Path) -> None:
    # Given a path with stale suffix after the cursor.
    (tmp_path / 'data file.yaml').touch()
    with terminal_process(tmp_path) as child:
        child.until(b'notify>')
        # When moving before WRONG and completing with actual Tab.
        child.send(b'config use "data fWRONG" --other\x01' + b'\x1b[C' * 18 + b'\t\r')
        result = child.receipt()
        # Then the token including its old closing quote is replaced, preserving later text.
        assert result['line'] is not None
        assert execution_argv(result['line']) == ('config', 'use', 'data file.yaml', '--other')


def test_clears_input_when_ctrl_c_is_pressed_and_ctrl_d_has_nonempty_buffer(
    tmp_path: Path,
) -> None:
    # Given a real prompt and an unsafe partial paste.
    with terminal_process(tmp_path) as child:
        child.until(b'notify>')
        # When Ctrl-C clears it and Ctrl-D is pressed on nonempty input.
        child.send(b'CANARY\x03status\x04\r')
        result = child.receipt()
        # Then Ctrl-D did not exit and the discarded input cannot enter history.
        assert result['line'] == 'status'
        child.until(b'HISTORY ')
        assert json.loads(child.until(b'\n')) == ['status']


def test_exits_and_restores_terminal_when_ctrl_d_is_pressed_on_empty_input(tmp_path: Path) -> None:
    # Given a fresh real prompt.
    with terminal_process(tmp_path) as child:
        child.until(b'notify>')
        # When EOF is entered on an empty buffer.
        child.send(b'\x04')
        result = child.receipt()
        # Then the public EOF contract returns a canonical echoing terminal.
        assert result == {'line': None, 'canonical': True, 'echo': True,
                          'event_loop': False, 'columns': 80}


@pytest.mark.parametrize(('keys', 'expected'), [
    (b'XXstatus\x01\x04\x04\x05\x15status bad\x17\r', 'status '),
    (b'statXus\x1b[H\x1b[C\x1b[C\x1b[C\x1b[C\x04\x1b[F\r', 'status'),
    (b'bad\x01\x0bhelp\x01\x1b[C\x05\r', 'help'),
])
def test_edits_line_when_emacs_navigation_and_kill_keys_are_used(
    tmp_path: Path, keys: bytes, expected: str,
) -> None:
    # Given normal shell-like character editing without shell execution.
    with terminal_process(tmp_path) as child:
        child.until(b'notify>')
        # When public Emacs key sequences edit the buffer; Then the returned text reflects them.
        child.send(keys)
        assert child.receipt()['line'] == expected


def test_recalls_history_when_arrows_and_reverse_search_are_used(tmp_path: Path) -> None:
    # Given a safe previous command and two later read-one-command calls.
    with terminal_process(tmp_path, count=3) as child:
        child.until(b'notify>')
        child.send(b'queue list --limit 20\r')
        assert child.receipt()['line'] == 'queue list --limit 20'
        child.until(b'notify>')
        child.send(b'\x1b[A\x1b[Bstatus\r')
        assert child.receipt()['line'] == 'status'
        child.until(b'notify>')
        # When reverse search finds the older entry and accepts it.
        child.send(b'\x12queue\r\r')
        # Then search uses the same admitted history rather than raw file history.
        assert child.receipt()['line'] == 'queue list --limit 20'


def test_hands_off_canonical_input_when_prompt_returns_and_terminal_resizes(tmp_path: Path) -> None:
    # Given a prompt starting at 80 columns.
    with terminal_process(tmp_path, count=2, handoff=True) as child:
        child.until(b'notify>')
        child.resize(120)
        # When a command returns and ordinary foreground input takes ownership.
        child.send(b'status\r')
        result = child.receipt()
        assert result['columns'] == 120
        assert result['canonical'] and result['echo'] and not result['event_loop']
        child.until(b'canonical> ')
        child.send('foreground \u6d4b\u8bd5\n'.encode())
        child.until('HANDOFF foreground \u6d4b\u8bd5'.encode())
        child.until(b'notify>')
        child.send(b'help\r')
        # Then a new prompt works after a canonical foreground reader has completed.
        assert child.receipt()['line'] == 'help'
        child.until(b'canonical> ')
        child.send(b'done\n')
        child.until(b'HISTORY ')


def test_keeps_cold_imports_independent_when_toolkit_is_unavailable() -> None:
    # Given a fresh interpreter with an import hook rejecting the optional interactive toolkit.
    code = '''
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith('prompt_toolkit'):
            raise RuntimeError('toolkit imported on cold path')
sys.meta_path.insert(0, Block())
from relay_engine.infrastructure import ctrl_terminal, ctrl_completion, ctrl_history, ctrl_logs
from relay_engine.cli import main
raise SystemExit(main(['--help']))
'''
    # When importing adapters and using legacy help; Then terminal setup is never required.
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, check=False,
                            env=os.environ | {'PYTHONPATH': str(Path('src').absolute())})
    assert result.returncode == 0, result.stderr


def test_selects_next_candidate_when_tab_cycles_real_completion_menu(tmp_path: Path) -> None:
    # Given several fixed choices in the real prompt menu.
    with terminal_process(tmp_path) as child:
        child.until(b'notify>')
        child.send(b'queue list --status \t')
        child.until(b'pending')
        # When Tab advances the menu and Enter submits it; Then the next choice is used.
        child.send(b'\t\r')
        assert child.receipt()['line'] == 'queue list --status retry'


def test_keeps_editing_when_editor_and_suspend_escape_keys_are_pressed(tmp_path: Path) -> None:
    # Given system, editor and suspend escapes are disabled on the real PromptSession.
    with terminal_process(tmp_path) as child:
        child.until(b'notify>')
        # When editor and suspend sequences are entered; Then normal input still returns.
        child.send(b'status\x18\x05\x1a\r')
        assert child.receipt()['line'] == 'status'
