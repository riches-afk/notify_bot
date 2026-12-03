import json
import os
import subprocess
import sys
import termios
from pathlib import Path
from typing import Final

import pytest

from relay_engine.cli import main
from tests.unit.cli_diagnostics_fixture import expected_diagnostic

COLD_LAUNCH: Final = """
import os
import socket
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

for name in (
    'nio', 'apprise', 'vodozemac', 'peewee',
    'relay_engine.infrastructure.registry', 'relay_engine.infrastructure.secrets',
    'relay_engine.infrastructure.matrix_onboarding_files',
    'relay_engine.application.config_check', 'relay_engine.application.matrix_credentials',
    'relay_engine.application.matrix_operations',
):
    sys.modules[name] = None

from relay_engine.cli import main

config = Path(sys.argv[-1]).absolute()
original_open = os.open

def config_open(
    path: str | bytes | os.PathLike[str] | os.PathLike[bytes], flags: int,
    mode: int = 0o777, *, dir_fd: int | None = None,
) -> int:
    if (os.fsdecode(path) not in {'/', *config.parts[1:]}
            or flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)):
        raise AssertionError('unexpected filesystem access')
    return original_open(path, flags, mode, dir_fd=dir_fd)

with (
    patch.dict(os.environ, {}, clear=True),
    patch('os.open', config_open),
    patch('os.mkdir', side_effect=AssertionError('mkdir')),
    patch('os.scandir', side_effect=AssertionError('directory scan')),
    patch('os.listdir', side_effect=AssertionError('directory listing')),
    patch('sqlite3.connect', side_effect=AssertionError('database open')),
    patch('socket.socket.connect', side_effect=AssertionError('network connect')),
    patch('socket.getaddrinfo', side_effect=AssertionError('DNS lookup')),
):
    raise SystemExit(main(sys.argv[1:]))
"""


def _configuration(root: Path, state: str) -> Path:
    base = root / 'managed'
    if state == 'corrupt':
        for client_id in ('0', '18446744073709551615', '991'):
            credential = base / 'credential' / f'{client_id}.json'
            credential.parent.mkdir(parents=True, exist_ok=True)
            credential.write_text('private-broken-credential', encoding='utf-8')
            crypto = base / 'crypto' / client_id
            crypto.mkdir(parents=True)
            (crypto / 'crypto.db').write_bytes(b'private-broken-crypto')
    path = root / 'relay.yaml'
    path.write_text(f'''
schema_version: 1
matrix: {{base_path: {base}}}
storage: {{sqlite_path: {root / 'inbox.db'}}}
sources:
  - id: unknown_source
    plugin: unavailable_source
clients:
  - id: '0'
    plugin: matrix_e2ee
    options: {{private_option: private-option-value}}
  - id: '18446744073709551615'
    plugin: matrix_e2ee
    enabled: false
  - id: '12'
    plugin: matrix_e2ee
  - id: other
    plugin: unavailable_client
targets:
  - id: active_room
    client_id: '0'
    destination: {{url_env: MISSING_ROOM}}
  - id: disabled_room
    client_id: '18446744073709551615'
    destination: {{url_env: MISSING_DISABLED_ROOM}}
  - id: second_room
    client_id: '0'
    destination: {{url_env: MISSING_SECOND_ROOM}}
  - id: other_room
    client_id: other
    destination: {{url_env: MISSING_OTHER_ROOM}}
''', encoding='utf-8')
    return path


@pytest.mark.parametrize('state', ['missing', 'corrupt'])
@pytest.mark.parametrize('controller', [False, True])
def test_lists_registered_ids_when_identity_state_is_unavailable(
    tmp_path: Path, state: str, controller: bool,
) -> None:
    # Given registered enabled/disabled identities, unknown plugins and no usable state/secrets.
    config = _configuration(tmp_path, state)
    before = {path.relative_to(tmp_path): path.read_bytes()
              for path in tmp_path.rglob('*') if path.is_file()}
    launch = (['-m', 'relay_engine.cli_ctrl', '--workspace', str(tmp_path)] if controller
              else ['-c', COLD_LAUNCH])
    # When invoking the actual main CLI, directly or through the controller's real child.
    result = subprocess.run(
        [sys.executable, *launch, 'matrix', 'lsid', '-c', str(config)],
        env={**os.environ, 'PYTHONPATH': 'src', 'PYTHONDONTWRITEBYTECODE': '1'},
        capture_output=True, text=True, check=False, timeout=15,
    )
    # Then only YAML registrations are reported; target bindings and disabled IDs survive.
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'identities': [
        {'client_id': '0', 'enabled': True, 'target_ids': ['active_room', 'second_room']},
        {'client_id': '18446744073709551615', 'enabled': False,
         'target_ids': ['disabled_room']},
        {'client_id': '12', 'enabled': True, 'target_ids': []},
    ]}
    after = {path.relative_to(tmp_path): path.read_bytes()
             for path in tmp_path.rglob('*') if path.is_file()
             and 'runtime' not in path.relative_to(tmp_path).parts}
    assert after == before
    assert (tmp_path / 'managed').exists() == (state == 'corrupt')


def test_lists_empty_report_when_yaml_has_no_registered_matrix_clients(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given an empty Matrix root declaration with no on-disk root.
    config = tmp_path / 'relay.yaml'
    config.write_text('schema_version: 1\nmatrix: {}\n', encoding='utf-8')
    # When listing through main.
    result = main(('matrix', 'lsid', '-c', str(config)))
    # Then an empty safe report succeeds without creating state.
    assert result == 0
    assert capsys.readouterr().out.strip() == '{"identities": []}'
    assert list(tmp_path.iterdir()) == [config]


@pytest.mark.parametrize('document', [None, 'schema_version: [private-invalid-value'])
def test_reports_safe_failure_when_listing_yaml_is_missing_or_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], document: str | None,
) -> None:
    # Given a missing file or invalid YAML containing private details.
    config = tmp_path / 'private-config.yaml'
    if document is not None:
        config.write_text(document, encoding='utf-8')
    # When main attempts a structural listing.
    result = main(('matrix', 'lsid', '-c', str(config)))
    # Then the ordinary Matrix failure contract reveals neither input nor paths.
    assert result == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        'result': 'failed', 'category': 'configuration',
        'diagnostic': expected_diagnostic({
            'code': 'configuration_invalid', 'field': 'matrix',
            'reason': 'registered Matrix identities could not be read',
        }, 'invalid configuration at matrix: registered Matrix identities could not be read'),
    }
    assert captured.err == ''


@pytest.mark.parametrize('arguments', [(), ('--client-id', '0')])
def test_rejects_usage_when_lsid_config_is_missing_or_client_selection_is_supplied(
    arguments: tuple[str, ...],
) -> None:
    # Given a missing required config or an unsupported client selector.
    options = arguments if not arguments else ('-c', 'unused.yaml', *arguments)
    # When invoking the actual parser through main; Then reject usage before any operation.
    with pytest.raises(SystemExit) as raised:
        main(('matrix', 'lsid', *options))
    assert raised.value.code == 2


@pytest.mark.parametrize('answer', [b'y\n', b'yes\n', b'Y\n', b'\x04'])
def test_deletes_only_after_exact_confirmation_when_credentials_and_sdk_are_unusable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    answer: bytes,
) -> None:
    from tests.application.matrix_identity_deletion_fixture import deletion_case
    from tests.infrastructure.matrix_onboarding_terminal_fixture import terminal_pair

    # Given broken credentials/crypto, missing secrets and an actual canonical terminal.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    before = case.owned_bytes(), case.config.read_bytes()
    for module in ('nio', 'apprise', 'vodozemac', 'peewee',
                   'relay_engine.infrastructure.registry',
                   'relay_engine.infrastructure.matrix_onboarding_files',
                   'relay_engine.application.matrix_identity_registration',
                   'relay_engine.application.matrix_operations'):
        monkeypatch.setitem(sys.modules, module, None)
    with terminal_pair() as terminal:
        original = termios.tcgetattr(terminal.input.fileno())
        monkeypatch.setattr(sys, 'stdin', terminal.input)
        monkeypatch.setattr(sys, 'stderr', terminal.output)
        terminal.send(answer)
        # When main awaits the real deletion service and console with a positional ID.
        result = main(('matrix', 'deleteid', '-c', str(case.config), '7'))
        # Then only lowercase y removes state; all other answers/EOF retain exact bytes.
        assert termios.tcgetattr(terminal.input.fileno()) == original
        manifest = terminal.drain().decode()
    confirmed = answer == b'y\n'
    assert result == (0 if confirmed else 1)
    assert json.loads(capsys.readouterr().out) == {
        'client_id': '7', 'status': 'deleted' if confirmed else 'cancelled',
    }
    assert 'credential/7.json' in manifest and 'crypto/7/owner.lock' in manifest
    assert 'delivery_client_rate_limits' in manifest and 'delivery_target_limits' in manifest
    assert '{broken-secret' not in manifest and str(tmp_path) not in manifest
    if confirmed:
        assert not case.layout.credential_path(case.request.client_id).exists()
        assert not case.layout.crypto_store_path(case.request.client_id).exists()
        assert set(case.owned_bytes()) == {
            'credential/8.json', 'credential/.8.json.onboarding.lock',
            'crypto/8/crypto.db', 'crypto/8/owner.lock',
        }
        assert "id: '7'" not in case.config.read_text()
    else:
        assert (case.owned_bytes(), case.config.read_bytes()) == before
