import json
import sqlite3
from pathlib import Path

import pytest

from tests.application.ctrl_console_fixture import ConsoleLaunch, managed_workspace
from tests.application.ctrl_console_fixture import established_console_process as console_process


@pytest.mark.parametrize('columns', [80, 120])
def test_opens_real_repl_and_returns_after_errors_when_stdin_is_a_tty(
    tmp_path: Path, columns: int,
) -> None:
    # Given the actual source entrypoint attached to a real terminal.
    with console_process(ConsoleLaunch(tmp_path, columns=columns)) as child:
        child.prompt()
        # When real parser help and invalid syntax run in the same console.
        child.command('help dlq requeue', b'relayctl dlq requeue')
        child.command('status --unknown CANARY', b'invalid command syntax')
        child.command('status | start', b'without shell evaluation')
        child.command('logs', b'no recorded launch')
        # Then explicit exit succeeds independently of earlier failures.
        assert child.finish() == 0
        assert b'Traceback' not in child.raw


def test_uses_edited_literal_path_when_real_tab_is_pressed_mid_token(tmp_path: Path) -> None:
    # Given a spaced CJK configuration and stale suffix after the input cursor.
    (tmp_path / 'data file-\u6d4b\u8bd5.yaml').write_text('schema_version: 1\n')
    with console_process(ConsoleLaunch(tmp_path)) as child:
        child.prompt()
        # When completing the entire token in the production REPL.
        child.send(b'config use "data fWRONG"\x01' + b'\x1b[C' * 18 + b'\t\r')
        child.until(b'selection saved')
        child.prompt()
        # Then the real settings publication contains the exact literal reference.
        settings = json.loads((tmp_path / 'runtime/notify_bot_ctrl/settings.json').read_bytes())
        assert Path(settings['selected_config']).name == 'data file-\u6d4b\u8bd5.yaml'
        assert child.finish() == 0


def test_clears_real_recall_and_disk_when_history_clear_is_submitted(tmp_path: Path) -> None:
    # Given a prior admitted command in the actual prompt history.
    with console_process(ConsoleLaunch(tmp_path)) as child:
        child.prompt()
        child.command('help dlq requeue', b'relayctl dlq requeue')
        # When history is cleared; Then disk and subsequent arrow recall are empty.
        child.command('history clear', b'history cleared')
        assert (tmp_path / 'runtime/notify_bot_ctrl/history.jsonl').read_bytes() == b''
        child.send(b'\x1b[Ahelp logs\r')
        child.until(b'notify_bot_ctrl logs')
        child.prompt()
        assert child.finish(b'\x04') == 0


def test_updates_session_selection_when_explicit_config_use_follows_outer_override(
    tmp_path: Path,
) -> None:
    # Given an invalid outer config selection and a valid replacement with a literal shell name.
    (tmp_path / 'runtime').mkdir(mode=0o700)
    selected = tmp_path / 'runtime' / 'literal ;$ file.yaml'
    selected.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/selected.db}\n')
    with console_process(ConsoleLaunch(tmp_path, ('-c', 'missing.yaml'))) as child:
        child.prompt()
        # When selecting and explicitly consenting to migration in this same session.
        child.command('config use "runtime/literal ;$ file.yaml"', b'selection saved')
        child.send(b'db migrate\r')
        child.until(b'[y/N]')
        child.send(b'y\n')
        child.until(b'"result": "completed"')
        child.prompt()
        # Then the actual database uses the new default, not the outer override.
        with sqlite3.connect(tmp_path / 'runtime/selected.db') as database:
            assert database.execute('SELECT version FROM schema_migrations').fetchall() == [(1,)]
        assert child.finish() == 0


def test_drives_full_provider_free_lifecycle_when_commands_share_one_console(
    tmp_path: Path,
) -> None:
    # Given the real entrypoint, a minimal local config and no provider adapters.
    with managed_workspace(tmp_path), console_process(
        ConsoleLaunch(tmp_path, ('-c', 'runtime/config.yaml')),
    ) as child:
        child.prompt()
        # When every managed command is dispatched synchronously from this single session.
        child.command('start --wait-seconds 10', b'"ready": true')
        child.command('process status', b'"process": "running"')
        child.command('wait --wait-seconds 1', b'"ready": true')
        child.command('reload --wait-seconds 10', b'"replacement_ready": true')
        child.command('recover', b'"process": "running"')
        child.command('stop --wait-seconds 10', b'"reservation_released": true')
        # Then the physical stop completes and explicit exit succeeds.
        assert child.finish() == 0


@pytest.mark.parametrize('columns', [80, 120])
def test_edits_searches_and_resizes_when_real_repl_keys_are_used(
    tmp_path: Path, columns: int,
) -> None:
    # Given a real console and a CJK/spaced path at each supported terminal width.
    (tmp_path / '\u914d\u7f6e file.yaml').write_text('schema_version: 1\n')
    with console_process(ConsoleLaunch(tmp_path, columns=columns)) as child:
        child.prompt()
        child.command('help dlq requeue', b'relayctl dlq requeue')
        # When Emacs keys edit real commands and history search recalls an older entry.
        for keys in (
            b'bad\x01\x0bhelp logs\x01\x1b[C\x05\r',
            b'XXhelp logs\x01\x04\x04\x05\x15help logs BAD\x17\r',
            b'helXp logss\x1b[H\x1b[C\x1b[C\x1b[C\x04\x1b[F\x7f\r',
            b'\x1b[A\r',
            b'CANARY\x03help logs\x04\r',
        ):
            child.send(keys)
            child.until(b'notify_bot_ctrl logs')
            child.prompt()
        child.send(b'\x12dlq\r\r')
        child.until(b'relayctl dlq requeue')
        child.prompt()
        child.resize(120 if columns == 80 else 80)
        child.send('config use "\u914d\u7f6e f'.encode() + b'\t\r')
        child.until(b'selection saved')
        child.prompt()
        # Then publication keeps the literal Unicode path and excludes discarded/free input.
        settings = json.loads((tmp_path / 'runtime/notify_bot_ctrl/settings.json').read_bytes())
        assert Path(settings['selected_config']).name == '\u914d\u7f6e file.yaml'
        raw = (tmp_path / 'runtime/notify_bot_ctrl/history.jsonl').read_bytes()
        assert b'CANARY' not in raw and b'config use' not in raw
        assert child.finish(b'\x04') == 0
