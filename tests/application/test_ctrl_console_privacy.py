import json
import subprocess
import sys
from pathlib import Path

import pytest

from relay_engine.domain.ctrl_state import CtrlSettings
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from tests.application.ctrl_console_fixture import ConsoleLaunch, console_process, environment


@pytest.mark.parametrize('answer', [b'n\n', b'\x04'])
def test_declines_mutation_when_confirmation_is_negative_or_eof(
    tmp_path: Path, answer: bytes,
) -> None:
    # Given real REPL-only consent before a database mutation.
    config = tmp_path / 'config.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/declined.db}\n')
    with console_process(ConsoleLaunch(tmp_path, ('-c', 'config.yaml'))) as child:
        child.prompt()
        # When consent is declined or canonical input receives EOF.
        child.send(b'db migrate\r')
        child.until(b'[y/N]')
        child.send(answer)
        child.until(b'operation cancelled')
        child.prompt()
        # Then no side effect ran and the actual console remains usable.
        assert not (tmp_path / 'runtime/declined.db').exists()
        assert child.finish() == 0


def test_refreshes_local_ids_when_config_use_changes_the_effective_selection(
    tmp_path: Path,
) -> None:
    # Given distinct secret-free ID views and a different outer config override.
    (tmp_path / 'old.yaml').write_text('clients: [{id: local_old}]\n')
    (tmp_path / 'new.yaml').write_text('clients: [{id: local_new, options: {token: CANARY}}]\n')
    with console_process(ConsoleLaunch(tmp_path, ('-c', 'old.yaml'))) as child:
        child.prompt()
        child.command('config use new.yaml', b'selection saved')
        # When actual Tab fills the current config ID, then Ctrl-C discards that free input.
        child.send(b'matrix inspect --client-id local_\t')
        child.until(b'local_new')
        child.send(b'\x03help logs\r')
        child.until(b'notify_bot_ctrl logs')
        child.prompt()
        # Then no candidate input or config secret enters safe history.
        raw = (tmp_path / 'runtime/notify_bot_ctrl/history.jsonl').read_bytes()
        assert b'local_new' not in raw and b'CANARY' not in raw
        assert child.finish() == 0


def test_preserves_clear_when_another_real_console_had_loaded_old_history(tmp_path: Path) -> None:
    # Given two real consoles sharing the stable history lock and an older admitted entry.
    with console_process(ConsoleLaunch(tmp_path)) as first:
        first.prompt()
        first.command('help dlq requeue', b'relayctl dlq requeue')
        with console_process(ConsoleLaunch(tmp_path)) as second:
            second.prompt()
            second.command('history clear', b'history cleared')
            # When the stale first console submits another admitted line.
            first.command('help logs', b'notify_bot_ctrl logs')
            # Then its append does not resurrect history cleared by the other console.
            path = tmp_path / 'runtime/notify_bot_ctrl/history.jsonl'
            assert [json.loads(line)['line'] for line in
                    path.read_bytes().splitlines()] == ['help logs']
            assert second.finish() == 0
        assert first.finish() == 0


def test_clears_outer_credentials_when_repl_selections_are_changed_explicitly(
    tmp_path: Path,
) -> None:
    # Given a valid config, an invalid outer credential override and an owned private reference.
    (tmp_path / 'config.yaml').write_text(
        'schema_version: 1\nstorage: {sqlite_path: runtime/unused.db}\n',
    )
    credentials = tmp_path / 'selected.json'
    credentials.touch(mode=0o600)
    with console_process(ConsoleLaunch(
        tmp_path, ('-c', 'config.yaml', '--matrix-credentials', 'missing.json'),
    )) as child:
        child.prompt()
        # When explicit use/clear replaces session selections before actual preflight.
        child.command('credentials use selected.json', b'selection saved')
        stored = json.loads((tmp_path / 'runtime/notify_bot_ctrl/settings.json').read_bytes())
        assert stored['selected_credentials'] == str(credentials)
        child.command('credentials clear', b'selection saved')
        child.command('config preflight', b'local preflight passed')
        # Then no old ready-file read or engine work occurs and the user file is preserved.
        assert credentials.exists()
        assert child.finish() == 0


def test_keeps_one_shot_actions_cold_when_toolkit_sdk_and_discovery_are_trapped(
    tmp_path: Path,
) -> None:
    # Given a selected unreadable credential reference and no engine database.
    config = tmp_path / 'config.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/absent.db}\n')
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        files.write(CtrlSettings(version=1, workspace=files.workspace,
                                 selected_config=str(config),
                                 selected_credentials=str(tmp_path / 'CANARY-missing.json')), lock)
    code = '''
import importlib.abc, importlib.metadata, sys
from unittest.mock import patch
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('prompt_toolkit', 'nio', 'apprise'):
            raise AssertionError('cold path imported interactive/provider code')
sys.meta_path.insert(0, Block())
from relay_engine.cli_ctrl import main
with patch('importlib.metadata.entry_points', side_effect=AssertionError('SDK discovery')):
    for words in (('help', 'logs'), ('history',), ('history', 'clear'),
                  ('logs',), ('exit',), ('quit',)):
        assert main(('--workspace', sys.argv[1], *words)) == 0
assert not any(name.split('.')[0] in ('prompt_toolkit', 'nio', 'apprise') for name in sys.modules)
'''
    # When actual entrypoint actions execute; Then no forbidden import/discovery/storage occurs.
    result = subprocess.run((sys.executable, '-c', code, str(tmp_path)), env=environment(),
                            capture_output=True, check=False, timeout=20)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / 'runtime/absent.db').exists()
    assert not (tmp_path / 'runtime/.absent.db.runtime').exists()
