import json
from pathlib import Path

from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent, CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from tests.application.ctrl_console_fixture import ConsoleLaunch, console_process, invoke


def test_starts_original_launch_once_when_recall_precedes_confirmed_first_use_db_repair(
    tmp_path: Path,
) -> None:
    # Given a fresh real console and a provider-free config with a missing DB parent.
    config = tmp_path / 'config.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: data/inbox.db}\n')
    root = tmp_path / 'runtime/notify_bot_ctrl'
    try:
        with console_process(ConsoleLaunch(tmp_path, ('-c', 'config.yaml'))) as child:
            child.until(b'Apply this repair? [y/N]: ')
            child.send(b'y\r')
            child.prompt()
            child.command('settings show', b'"selected_config"')
            assert [json.loads(line)['line'] for line in
                    (root / 'history.jsonl').read_bytes().splitlines()] == ['settings show']
            locks = {name: (root / name).stat().st_ino
                     for name in ('controller.lock', 'history.lock')}
            # When the admitted start command needs a first-use DB parent after recall was saved.
            child.send(b'start --wait-seconds 15\r')
            child.until(b'{"result": ')
            original = json.loads('{"result": ' + child.until(b'\n').decode())
            preview = child.until(b'Apply this repair? [y/N]: ')
            report = json.loads(preview.decode().splitlines()[0])
            assert original['diagnostic']['resource']['path'] == 'data'
            assert [(action['operation'], action['path'])
                    for action in report['repair_preview']['actions']] == [('mkdir', 'data')]
            assert [json.loads(line)['line'] for line in
                    (root / 'history.jsonl').read_bytes().splitlines()] == [
                        'settings show', 'start --wait-seconds 15']
            assert not (tmp_path / 'data').exists()
            assert not (root / 'state.json').exists()
            assert list((root / 'launches').iterdir()) == []
            child.send(b'y\r')
            startup = child.until(b'"ready": true') + child.prompt()
            # Then consent continues the original startup exactly once through real Ready state.
            with open_ctrl_files(tmp_path) as files:
                state = files.read(CtrlState)
                assert state is not None
                registration = files.read(CtrlChild, launch_id=state.launch_id)
                assert registration is not None and registration.status == 'ready'
                intent = files.read(CtrlIntent, launch_id=state.launch_id)
                assert intent is not None
                assert (intent.config_path, intent.database_path) == (
                    str(config), str(tmp_path / 'data/inbox.db'))
                assert [path.name for path in (root / 'launches').iterdir()] == [state.launch_id]
            assert startup.count(b'"ready": true') == 1
            assert startup.count(b'"repair": "completed"') == 1
            assert (tmp_path / 'data/inbox.db').is_file()
            assert {name: (root / name).stat().st_ino for name in locks} == locks
            assert child.finish() == 0
    finally:
        assert invoke(tmp_path, 'stop', '--wait-seconds', '15').returncode == 0
