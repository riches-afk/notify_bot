import json
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.cli import main
from relay_engine.cli_ctrl_child import main as child_main
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    FilesystemDetail,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SchedulerError, SourceError
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.domain.runtime_status import RuntimeStateError


@pytest.mark.parametrize('error, leading, detail', [
    (ConfigurationError('engine.log_file', 'cannot open log file'),
     'invalid runtime configuration', {'code': 'configuration_invalid',
                                      'field': 'engine.log_file',
                                      'reason': 'cannot open log file'}),
    (ValueConstraintError('private-canary'), 'invalid runtime settings',
     {'code': 'settings_invalid'}),
    (StorageError('full'), 'runtime operation failed',
     {'code': 'storage_failed', 'category': 'full'}),
    (MatrixStorageError('locked'), 'runtime operation failed',
     {'code': 'matrix_storage_failed', 'reason': 'locked'}),
    (RuntimeStateError('ownership'), 'runtime operation failed',
     {'code': 'runtime_state_failed', 'category': 'ownership'}),
    (SendError('permanent', code='secret_missing'), 'runtime operation failed',
     {'code': 'delivery_failed', 'error_code': 'secret_missing', 'category': 'permanent'}),
    (SourceError('checkpoint'), 'runtime operation failed',
     {'code': 'source_failed', 'error_code': 'checkpoint'}),
    (SchedulerError('callback'), 'runtime operation failed',
     {'code': 'scheduler_failed', 'error_code': 'callback'}),
    (RoutingError('snapshot_incompatible'), 'runtime operation failed',
     {'code': 'routing_failed', 'error_code': 'snapshot_incompatible'}),
])
def test_preserves_concrete_details_when_runtime_boundary_handles_known_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
    error: Exception, leading: str, detail: dict[str, JsonValue],
) -> None:
    # Given a provider-free configuration and a typed failure with a private chained cause.
    config = tmp_path / 'relay.yaml'
    config.write_text('schema_version: 1\n', encoding='utf-8')
    error.__cause__ = OSError('private-canary')
    # When the public CLI handles the failure after its ordinary configuration read.
    with (patch('relay_engine.bootstrap.run', side_effect=error),
          pytest.raises(SystemExit) as raised):
        main(('run', '-c', str(config)))
    # Then the old first line and status survive, with only typed diagnostic details added.
    output = capsys.readouterr()
    first, diagnostic = output.err.split('\n', 1)
    assert (raised.value.code, output.out, first) == (1, '', leading)
    assert json.loads(diagnostic)['detail'] == detail
    assert 'private-canary' not in output.out + output.err


@pytest.mark.parametrize('words, leading', [
    (('status',), 'invalid operations configuration'),
    (('health',), 'invalid operations configuration'),
    (('queue', 'list'), 'invalid operations configuration'),
    (('db', 'migrate'), 'invalid operations configuration'),
    (('dlq', 'list'), 'invalid DLQ configuration'),
])
def test_preserves_yaml_reason_when_operations_configuration_is_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], words: tuple[str, ...], leading: str,
) -> None:
    # Given invalid YAML whose raw parser error would expose input.
    config = tmp_path / 'relay.yaml'
    config.write_text('schema_version: [private-canary', encoding='utf-8')
    # When a public cold operation reads the file.
    with pytest.raises(SystemExit) as raised:
        main((*words, '-c', str(config)))
    # Then its original stream/status remain, and YAML context is safe and concrete.
    output = capsys.readouterr()
    first, diagnostic = output.err.split('\n', 1)
    assert (raised.value.code, output.out, first) == (1, '', leading)
    assert json.loads(diagnostic)['detail'] == {
        'code': 'configuration_invalid', 'field': 'yaml', 'reason': 'invalid or unsafe YAML',
    }
    assert 'private-canary' not in output.err
    assert list(tmp_path.iterdir()) == [config]


@pytest.mark.parametrize('document', [
    'schema_version: 1\nprivate_canary: true\n',
    'schema_version: 1\nprivate_canary: ${ENV:PRIVATE_CANARY}\n',
    'schema_version: 1\nengine: {private_canary: true}\n',
])
def test_omits_untrusted_locations_when_config_check_reports_unknown_fields(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], document: str,
) -> None:
    # Given YAML keys that enter Pydantic locations or ENV-reference error paths.
    config = tmp_path / 'relay.yaml'
    config.write_text(document, encoding='utf-8')
    # When config check crosses the actual parser/validation boundary.
    with pytest.raises(SystemExit) as raised:
        main(('config', 'check', '-c', str(config)))
    # Then unavailable safe context is explicit rather than copying the apparently safe key.
    output = capsys.readouterr()
    assert (raised.value.code, output.out, output.err) == (
        1, '', 'configuration validation failed; details unavailable\n',
    )


@pytest.mark.parametrize('error', [
    ConfigurationError('engine.log_file', 'private-canary'),
    ConfigurationError('private_canary', 'invalid value'),
    ConfigurationError('targets.0.destination.url_env', 'proxy credential is unavailable'),
    ConfigurationError('network.proxy.username_env',
                       'Matrix room reference is not supplied by ready credentials'),
])
def test_omits_unknown_pair_when_configuration_pair_is_not_allowlisted(
    capsys: pytest.CaptureFixture[str], error: ConfigurationError,
) -> None:
    # Given recognized fragments whose combination does not prove the reported cause.
    # When the public config boundary translates it.
    with (patch('relay_engine.application.config_check.check_configuration', side_effect=error),
          pytest.raises(SystemExit)):
        main(('config', 'check', '-c', 'unused.yaml'))
    # Then neither untrusted half is echoed.
    assert capsys.readouterr().err == 'configuration validation failed; details unavailable\n'


def test_preserves_delivery_code_when_matrix_boundary_keeps_legacy_category(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a delivery failure that historically shares the Matrix configuration category.
    with patch('relay_engine.application.matrix_operations.inspect_matrix',
               side_effect=SendError('permanent', code='destination_invalid')):
        # When invoking the public Matrix CLI.
        result = main(('matrix', 'inspect', '-c', 'unused.yaml', '--client-id', '7'))
    # Then the legacy JSON fields remain, with the actual delivery code available separately.
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert (result, output.err, report['result'], report['category']) == (
        1, '', 'failed', 'configuration',
    )
    assert report['diagnostic']['detail'] == {
        'code': 'delivery_failed', 'error_code': 'destination_invalid', 'category': 'permanent',
    }


def test_preserves_retry_hint_when_matrix_session_is_rate_limited(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a safe retry hint without any SDK response text.
    with patch('relay_engine.application.matrix_operations.inspect_matrix',
               side_effect=MatrixSessionError('rate_limited', 2.5)):
        # When Matrix reports the expected session failure.
        result = main(('matrix', 'inspect', '-c', 'unused.yaml', '--client-id', '7'))
    # Then category and delay survive without an invented protocol cause.
    output = capsys.readouterr()
    assert (result, output.err) == (1, '')
    assert json.loads(output.out)['diagnostic']['detail'] == {
        'code': 'matrix_session_failed', 'category': 'rate_limited', 'retry_after_seconds': 2.5,
    }


def test_preserves_foundation_diagnostic_when_child_preparation_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a producer-owned filesystem diagnosis, distinct from its broad controller category.
    diagnostic = CtrlDiagnostic(stage='workspace', operation='stat',
                                resource=DiagnosticResource(kind='workspace'),
                                detail=FilesystemDetail(code='path_mode_mismatch',
                                                        expected_mode=0o700, actual_mode=0o755))
    with patch('relay_engine.cli_ctrl_child.prepare_child',
               side_effect=CtrlError('ownership', diagnostic=diagnostic)):
        # When the production child entrypoint handles preparation failure.
        result = child_main(('--workspace', '.', '--launch-id', 'launch', '--reservation-fd', '7'))
    # Then existing stderr leads the original shared diagnostic, without fabricated effects.
    output = capsys.readouterr()
    first, serialized = output.err.split('\n', 1)
    assert (result, output.out, first) == (1, '', 'managed runtime failed')
    report = json.loads(serialized)
    assert (report['code'], report['detail'], report['effects']) == (
        'path_mode_mismatch',
        {'code': 'path_mode_mismatch', 'expected_mode': 0o700, 'actual_mode': 0o755}, {},
    )


@pytest.mark.parametrize('child', [False, True])
def test_propagates_original_error_when_failure_is_unexpected(child: bool, tmp_path: Path) -> None:
    # Given an unexpected bug, outside the finite expected-error families.
    failure = RuntimeError('unexpected failure')
    config = tmp_path / 'relay.yaml'
    config.write_text('schema_version: 1\n', encoding='utf-8')
    # When either real entrypoint reaches the failing owner.
    target = 'relay_engine.cli_ctrl_child.prepare_child' if child else 'relay_engine.bootstrap.run'
    with patch(target, side_effect=failure), pytest.raises(RuntimeError) as raised:
        if child:
            child_main(('--workspace', '.', '--launch-id', 'launch', '--reservation-fd', '7'))
        else:
            main(('run', '-c', str(config)))
    # Then no generic diagnostic catch replaces the original exception.
    assert raised.value is failure
