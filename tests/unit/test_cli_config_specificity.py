import json
from pathlib import Path

import pytest

from relay_engine.application.cli_diagnostics import cli_error_report
from relay_engine.cli import main
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.llm_config_fixture import KEY_NAME, llm_text


@pytest.mark.parametrize('field, value, reason', [
    ('delivery_client_rate_limits', '1', 'unknown client id'),
    ('delivery_target_limits', '{}', 'unknown target id'),
])
def test_preserves_reference_selector_when_worker_id_uses_canonical_identifier(
    field: str, value: str, reason: str,
) -> None:
    # Given operational references using the same identifier grammar as configured IDs.
    selector = f'workers.{field}.missing-client_2'
    text = MINIMAL.replace('workers: {}',
                           f'workers: {{{field}: {{missing-client_2: {value}}}}}')
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry(), ENVIRONMENT)
    # When the actual producer error crosses the structured diagnostic boundary.
    report = cli_error_report(raised.value)
    # Then the reference and its proven reason survive without broadening other paths.
    assert report['detail'] == {
        'code': 'configuration_invalid', 'field': selector, 'reason': reason,
    }


@pytest.mark.parametrize('text, field, name', [
    ('schema_version: 1\n' + llm_text(), 'llm', KEY_NAME),
    ('schema_version: 1\nclients: [{id: client, plugin: apprise}]\n'
     'targets: [{id: room, client_id: client, destination: {url_env: RELAY_URL}}]\n',
     'targets.0.destination.url_env', 'RELAY_URL'),
    ('schema_version: 1\nnetwork: {proxy: {enabled: true, url: "socks5://localhost:1080", '
     'username_env: RELAY_USER, password_env: RELAY_PASSWORD}}\n',
     'network.proxy.username_env', 'RELAY_USER'),
])
def test_reports_environment_name_when_config_preflight_requires_missing_reference(
    text: str, field: str, name: str,
) -> None:
    # Given real reference validators with no configured key in the environment.
    with pytest.raises(ConfigurationError) as raised:
        parse_configuration(text, builtin_registry(), {})
    # When a CLI surface serializes the configuration failure.
    report = cli_error_report(raised.value)
    # Then the name is typed context, with existing field and reason semantics preserved.
    assert report['detail'] == {
        'code': 'configuration_invalid', 'field': field,
        'reason': 'required environment variable is unset', 'environment_name': name,
    }
    assert name in str(report['summary'])


def test_names_missing_reference_when_public_config_check_has_unrelated_credentials(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a missing reference and an unrelated credential value that must remain private.
    monkeypatch.delenv('RELAY_URL', raising=False)
    monkeypatch.setenv('UNRELATED_AUTH', 'Bearer private-secret-canary')
    config = tmp_path / 'relay.yaml'
    config.write_text('schema_version: 1\nclients: [{id: client, plugin: apprise}]\n'
                      'targets: [{id: room, client_id: client, '
                      'destination: {url_env: RELAY_URL}}]\n', encoding='utf-8')
    # When the public config check performs its names-only preflight.
    with pytest.raises(SystemExit) as raised:
        main(('config', 'check', '-c', str(config)))
    # Then users can identify the missing reference without disclosing credential values.
    output = capsys.readouterr()
    assert (raised.value.code, output.out) == (1, '')
    assert 'targets.0.destination.url_env' in output.err
    assert 'RELAY_URL' in output.err
    assert 'is unset' in output.err
    assert 'private-secret-canary' not in output.err


@pytest.mark.parametrize('error', [
    ConfigurationError('workers.delivery_target_limits.https://private-canary@host',
                       'unknown target id'),
    ConfigurationError('workers.delivery_target_limits.private-canary\n', 'unknown target id'),
    ConfigurationError('workers.delivery_target_limits.private-canary.extra', 'unknown target id'),
    ConfigurationError('workers.delivery_target_limits.' + 'a' * 161, 'unknown target id'),
    ConfigurationError('workers.delivery_target_limits.private_canary', 'unknown client id'),
    ConfigurationError('workers.delivery_client_rate_limits.private_canary', 'unknown target id'),
    ConfigurationError('clients.00.plugin', 'client plugin does not support the configured proxy'),
    ConfigurationError('clients.0.plugin', 'source plugin does not support the configured proxy'),
    ConfigurationError('config.network.proxy.private_canary', 'invalid value'),
    ConfigurationError('config.network.proxy.url', 'https://private-canary@host'),
    ConfigurationError('workers.delivery_lease_seconds', 'Bearer private-secret-canary'),
    ConfigurationError('llm', 'environment variable https://private-canary@host is unset'),
    ConfigurationError('llm', 'environment variable PRIVATE_CANARY\x1b[31m is unset'),
    ConfigurationError('llm', 'environment variable PRIVATE_CANARY is unset\n'),
    ConfigurationError('llm', 'environment variable ' + 'A' * 161 + ' is unset'),
    ConfigurationError('private_canary', 'environment variable REAL_NAME is unset'),
])
def test_omits_untrusted_context_when_path_or_reason_is_outside_audited_grammar(
    error: ConfigurationError,
) -> None:
    # Given arbitrary values disguised as fields, references, or expected failure text.
    error.__cause__ = ValueError('private-secret-canary')
    # When the structured CLI report handles this untrusted metadata.
    report = cli_error_report(error)
    # Then neither half nor its chained cause is promoted into safe diagnostic context.
    assert report['detail'] == {'code': 'configuration_details_unavailable'}
    assert report['summary'] == 'configuration validation failed; details unavailable'
    assert 'canary' not in json.dumps(report)
