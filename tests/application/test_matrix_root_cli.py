import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from relay_engine.domain.matrix_storage import MatrixStorageLayout
from relay_engine.infrastructure.matrix_storage import open_matrix_root


@pytest.mark.parametrize('command', [('run',), ('matrix', 'inspect', '--client-id', '7')])
def test_reports_safe_failure_when_matrix_root_is_exclusively_owned(
    tmp_path: Path, command: tuple[str, ...],
) -> None:
    # Given maintenance ownership and a configured identity whose files need not be read.
    root = tmp_path / 'matrix'
    root.mkdir(mode=0o700)
    config = tmp_path / 'relay.yaml'
    config.write_text(json.dumps({
        'schema_version': 1, 'matrix': {'base_path': str(root)},
        'storage': {'sqlite_path': str(tmp_path / 'inbox.db')},
        'clients': [{'id': '7', 'plugin': 'matrix_e2ee'}],
        'targets': [{'id': 'room', 'client_id': '7', 'destination': {'url_env': 'ROOM'}}],
    }))
    with open_matrix_root(MatrixStorageLayout(root), exclusive=True):
        # When the real CLI attempts Runtime or offline management admission.
        result = subprocess.run(
            [sys.executable, '-m', 'relay_engine', *command, '-c', str(config)],
            cwd=tmp_path, text=True, capture_output=True, check=False, timeout=10,
            env={**os.environ, 'PYTHONPATH': str(Path(__file__).parents[2] / 'src'),
                 'PYTHONDONTWRITEBYTECODE': '1'},
        )
    # Then contention is an expected safe failure before inbox or identity access.
    assert result.returncode == 1
    assert 'Traceback' not in result.stdout + result.stderr
    assert not (tmp_path / 'inbox.db').exists()
    if command[0] == 'matrix':
        assert json.loads(result.stdout) == {
            'result': 'failed', 'category': 'storage', 'reason': 'locked',
        }
    else:
        assert result.stderr
