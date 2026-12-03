import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from relay_engine.application.ctrl_preparation import prepare_start
from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses


@pytest.mark.parametrize('words', [('status',), ('matrix', 'inspect', '--client-id', '7')])
def test_preserves_failure_output_when_controller_forwards_main_cli(
    tmp_path: Path, words: tuple[str, ...],
) -> None:
    # Given valid local storage and identical explicit config selection for both entrypoints.
    source = Path(__file__).resolve().parents[2] / 'src'
    environment = {**os.environ, 'PYTHONPATH': str(source), 'PYTHONDONTWRITEBYTECODE': '1'}
    config = tmp_path / 'private-canary.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/inbox.db}\n'
                      'matrix: {base_path: runtime/matrix}\n', encoding='utf-8')
    with open_ctrl_files(tmp_path, create=True):
        (tmp_path / 'runtime/matrix').mkdir(mode=0o700)
    arguments = (*words, '-c', str(config))
    # When the real controller launches its ordinary foreground main CLI.
    direct = subprocess.run((sys.executable, '-m', 'relay_engine', *arguments), cwd=tmp_path,
                            env=environment, capture_output=True, text=True,
                            check=False, timeout=15)
    forwarded = subprocess.run(
        (sys.executable, '-m', 'relay_engine.cli_ctrl', '--workspace', str(tmp_path), *arguments),
        cwd=tmp_path, env=environment, capture_output=True, text=True, check=False, timeout=15,
    )
    # Then the controller adds no wrapper text and preserves both output channels and status.
    assert (forwarded.returncode, forwarded.stdout, forwarded.stderr) == (
        direct.returncode, direct.stdout, direct.stderr,
    )
    assert forwarded.returncode == 1
    assert 'private-canary' not in forwarded.stdout + forwarded.stderr


def test_records_safe_child_details_when_runtime_cannot_open_log(tmp_path: Path) -> None:
    # Given a fully prepared provider-free launch whose log parent does not exist.
    with open_ctrl_files(tmp_path, create=True) as files:
        config = tmp_path / 'relay.yaml'
        config.write_text('schema_version: 1\nengine: {log_file: private-canary/log.jsonl}\n'
                          'storage: {sqlite_path: runtime/inbox.db}\n', encoding='utf-8')
        intent = prepare_start(files, config)
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            files.create_launch(intent.launch_id, lock)
            files.write(intent, lock)
            files.write(CtrlState(version=2, workspace=files.workspace, launch_id=intent.launch_id,
                                  operation_id=intent.operation_id, operation='start',
                                  phase='registering', updated_at_ms=intent.created_at_ms), lock)
        # When the fixed production child runs through the real inherited output descriptor.
        child = CtrlProcesses(files).spawn(intent.launch_id)
        exited = child.wait(15)
        # Then output.log preserves a concrete safe diagnosis without claiming parent knowledge.
        assert exited is not None and exited.exit_code == 1
        output = (tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id
                  / 'output.log').read_text(encoding='utf-8')
        first, serialized = output.split('\n', 1)
        assert first == 'managed runtime failed'
        diagnostic = json.loads(serialized)
        assert diagnostic['detail'] == {
            'code': 'configuration_invalid', 'field': 'engine.log_file',
            'reason': 'cannot open log file',
        }
        assert diagnostic['effects'] == {}
        assert 'private-canary' not in output
        assert 'Traceback' not in output
        assert not (tmp_path / 'runtime/inbox.db').exists()
