import json
from pathlib import Path

import pytest

from relay_engine.cli import main
from relay_engine.domain.models import JsonValue


@pytest.mark.parametrize('value', ['', ' \t', 'private-canary\x00', 42, True, []])
def test_explains_log_path_contract_when_config_check_rejects_log_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: JsonValue,
) -> None:
    # Given invalid path values, including private data hidden inside a NUL-bearing path.
    config = tmp_path / 'relay.yaml'
    config.write_text(json.dumps({'schema_version': 1, 'engine': {'log_file': value}}),
                      encoding='utf-8')
    # When the actual config-check parser reports this known schema field.
    with pytest.raises(SystemExit) as raised:
        main(('config', 'check', '-c', str(config)))
    # Then explain the proven field requirement without echoing input or guessing OS causes.
    output = capsys.readouterr()
    assert (raised.value.code, output.out, output.err) == (
        1, '', 'invalid configuration at config.engine.log_file: '
        'a nonblank log file path without NUL is required\n',
    )
    assert list(tmp_path.iterdir()) == [config]


def test_omits_environment_name_when_config_check_reports_missing_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a valid target whose required environment reference name is private.
    monkeypatch.delenv('PRIVATE_CANARY', raising=False)
    config = tmp_path / 'relay.yaml'
    config.write_text('schema_version: 1\nclients: [{id: client, plugin: apprise}]\n'
                      'targets: [{id: room, client_id: client, '
                      'destination: {url_env: PRIVATE_CANARY}}]\n', encoding='utf-8')
    # When config check validates references without loading the delivery SDK.
    with pytest.raises(SystemExit) as raised:
        main(('config', 'check', '-c', str(config)))
    # Then retain the structural selector while discarding the variable name and value.
    output = capsys.readouterr()
    assert (raised.value.code, output.out, output.err) == (
        1, '', 'invalid configuration at targets.0.destination.url_env: '
        'required environment variable is unset\n',
    )
