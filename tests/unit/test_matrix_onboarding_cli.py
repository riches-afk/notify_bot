import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.cli import main
from relay_engine.cli_arguments import Arguments, build_parser
from relay_engine.domain.ctrl_commands import COMMANDS
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.matrix_deletion import MatrixDeletionError
from relay_engine.domain.matrix_errors import (
    MatrixOnboardingTerminalError,
    MatrixSessionError,
    MatrixYamlError,
)
from relay_engine.domain.matrix_identity import MatrixIdentityError, MatrixIdentityRegistration
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.domain.models import JsonValue
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.matrix_yaml import capture_matrix_yaml
from tests.unit.cli_diagnostics_fixture import expected_diagnostic


def test_accepts_controller_contract_when_matrix_commands_are_forwarded() -> None:
    # Given the actual controller catalog, including its optional and mandatory selectors.
    parser = build_parser()
    for command in COMMANDS:
        if command.path[0] != 'matrix':
            continue
        argv = [*command.path, '-c', 'unused.yaml']
        for option in command.options:
            if option.names[0] == '-c':
                continue
            argv.append(option.names[0])
            if option.value is not None:
                argv.append(option.choices[0] if option.choices else '7')
        argv.extend('7' for operand in command.operands)
        # When parsing the complete forwarded command through the main CLI parser.
        result = parser.parse_args(argv, namespace=Arguments())
        # Then every catalog operation has a real matching main command.
        assert result.matrix_command == command.path[1]


@pytest.mark.parametrize('argv', [
    ('login', '--client-id', '7'), ('login', '--credentials', 'private.json'),
    ('login', '--crypto-store-path', 'private'), ('login', '--resume'),
    ('login', '--migrate-tofu'), ('login', '--trust-mode', 'unknown'),
    ('resume',), ('resume', '7'), ('resume', '--client-id', '7', '--target-id', 'room'),
    ('deleteid', '--client-id', '7'), ('deleteid', '7', '--yes'),
])
def test_rejects_usage_when_managed_identity_contract_is_violated(argv: tuple[str, ...]) -> None:
    # Given unsupported selectors or missing explicit resume selection.
    # When invoking the public entrypoint; Then reject usage before service work.
    with pytest.raises(SystemExit) as raised:
        main(('matrix', argv[0], '-c', 'unused.yaml', *argv[1:]))
    assert raised.value.code == 2


@pytest.mark.parametrize('command', ['resume', 'deleteid'])
@pytest.mark.parametrize('client_id', ['01', '1.0', '18446744073709551616', 'private-token'])
def test_rejects_id_without_diagnostics_when_id_is_not_canonical(
    command: str, client_id: str, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a value outside the canonical uint64 string contract.
    selector = ('--client-id', client_id) if command == 'resume' else (client_id,)
    # When parsing the ID at the CLI boundary.
    result = main(('matrix', command, '-c', 'unused.yaml', *selector))
    # Then no service receives invalid selection and no input value is exposed.
    assert result == 1
    assert json.loads(capsys.readouterr().out) == {
        'result': 'failed', 'category': 'configuration',
        'diagnostic': expected_diagnostic({'code': 'settings_invalid'},
                                          'operation settings are invalid; details unavailable'),
    }


@pytest.mark.parametrize('error, expected', [
    (MatrixIdentityError(parse_matrix_client_id('7'), 'private-target', 'publication'),
     {'category': 'identity', 'reason': 'publication', 'client_id': '7'}),
    (MatrixDeletionError(parse_matrix_client_id('7'), 'changed'),
     {'category': 'deletion', 'reason': 'changed', 'client_id': '7'}),
    (MatrixStorageError('locked'), {'category': 'storage', 'reason': 'locked'}),
    (CtrlError('ownership'), {'category': 'controller', 'reason': 'ownership'}),
    (RuntimeStateError('ownership'), {'category': 'runtime', 'reason': 'ownership'}),
    (CtrlError('binding'), {'category': 'controller', 'reason': 'binding'}),
    (MatrixYamlError('publication', published=True),
     {'category': 'yaml', 'reason': 'publication', 'published': True}),
    (MatrixOnboardingError('state'), {'category': 'onboarding', 'reason': 'state'}),
    (MatrixSessionError('permanent'), {'category': 'permanent', 'diagnostic': expected_diagnostic(
        {'code': 'matrix_session_failed', 'category': 'permanent'},
        'Matrix session failed: permanent; details unavailable', 'observation',
    )}),
    (MatrixOnboardingTerminalError('terminal'), {'category': 'terminal', 'reason': 'terminal'}),
    (ConfigurationError('private-config', 'private-token'), {
        'category': 'configuration', 'diagnostic': expected_diagnostic(
            {'code': 'configuration_details_unavailable'},
            'configuration validation failed; details unavailable',
        ),
    }),
    (ValueConstraintError('private-token'), {
        'category': 'configuration', 'diagnostic': expected_diagnostic(
            {'code': 'settings_invalid'}, 'operation settings are invalid; details unavailable',
        ),
    }),
])
def test_reports_safe_failure_when_application_service_rejects_request(
    error: Exception, expected: dict[str, JsonValue], capsys: pytest.CaptureFixture[str],
) -> None:
    # Given typed failures whose messages may contain private target/config/provider details.
    with patch('relay_engine.application.matrix_identity_registration.register_identity',
               side_effect=error):
        # When the real CLI boundary translates an application failure.
        result = main(('matrix', 'login', '-c', 'unused.yaml'))
    # Then only allowlisted structured fields cross the terminal boundary.
    captured = capsys.readouterr()
    assert result == 1
    assert json.loads(captured.out) == {'result': 'failed', **expected}
    assert captured.err == ''
    assert 'private-' not in captured.out


def test_preserves_verification_diagnostic_when_native_sas_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given the public SAS failure with safe protocol details.
    with patch('relay_engine.application.matrix_identity_registration.register_identity',
               side_effect=MatrixVerificationError('timeout', phase='done', origin='local')):
        # When reporting at the main CLI boundary.
        result = main(('matrix', 'login', '-c', 'unused.yaml'))
    # Then retain phase/origin/cancel details without raw SDK data.
    captured = capsys.readouterr()
    assert result == 1
    assert json.loads(captured.out)['category'] == 'verification'
    assert json.loads(captured.out)['diagnostic'] == expected_diagnostic(
        {'code': 'matrix_verification_failed', 'reason': 'timeout',
         'phase': 'done', 'origin': 'local'},
        'Matrix verification failed: timeout', 'observation',
    )
    assert 'Verification [timeout] phase=done origin=local cancel_code=none' in captured.err


@pytest.mark.parametrize('interruption', [EOFError, KeyboardInterrupt, asyncio.CancelledError])
def test_returns_failure_after_cleanup_when_service_is_interrupted(
    interruption: type[BaseException], capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a service interruption with an observable async cleanup before propagation.
    cleaned = []

    async def interrupted(request: MatrixIdentityRegistration) -> None:
        try:
            raise interruption
        finally:
            await asyncio.sleep(0)
            cleaned.append(True)

    with patch('relay_engine.application.matrix_identity_registration.register_identity',
               interrupted):
        # When the main CLI awaits the owning service.
        result = main(('matrix', 'login', '-c', 'unused.yaml'))
    # Then interruption is nonzero only after service cleanup and has a safe diagnostic.
    assert cleaned == [True]
    assert result == 1
    assert json.loads(capsys.readouterr().out) == {'result': 'failed', 'category': 'interrupted'}


@pytest.mark.parametrize('command', ['login', 'resume', 'deleteid'])
def test_help_is_cold_when_sdk_and_credentials_are_unavailable(command: str) -> None:
    # Given imports that would fail if command help attempted any provider/state work.
    code = '''
import sys
for module in ('nio', 'apprise', 'vodozemac', 'peewee',
               'relay_engine.infrastructure.registry',
               'relay_engine.infrastructure.matrix_onboarding_files',
               'relay_engine.application.matrix_identity_registration',
               'relay_engine.application.matrix_identity_deletion'):
    sys.modules[module] = None
from relay_engine.cli import main
raise SystemExit(main(sys.argv[1:]))
'''
    # When requesting help through the actual main entrypoint in a fresh interpreter.
    result = subprocess.run(
        [sys.executable, '-c', code, 'matrix', command, '--help'],
        env={**os.environ, 'PYTHONPATH': 'src', 'PYTHONDONTWRITEBYTECODE': '1'},
        capture_output=True, text=True, check=False, timeout=10,
    )
    # Then help succeeds before console, application, SDK or credential imports.
    assert result.returncode == 0, result.stderr
    assert '--config' in result.stdout


def test_publishes_retained_ready_when_resume_has_only_yaml_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from tests.application.matrix_identity_registration_fixture import saved_identity

    # Given a real retained Ready identity whose YAML publication has not completed.
    monkeypatch.chdir(tmp_path)
    case = saved_identity(tmp_path)
    before = case.layout.credential_path(case.client_id).read_bytes()
    with patch('relay_engine.application.matrix_identity_registration.complete_matrix_onboarding',
               side_effect=AssertionError('offline publication must not log in')):
        # When resuming through main with the exact retained ID.
        result = main(('matrix', 'resume', '-c', str(case.path), '--client-id', case.client_id))
    # Then the real service publishes registration and reports only identity/target, without health.
    assert result == 0
    assert json.loads(capsys.readouterr().out) == {
        'client_id': case.client_id, 'target_id': 'retained_room',
    }
    assert capture_matrix_yaml(case.path).document.config.clients[0].id == case.client_id
    assert case.layout.credential_path(case.client_id).read_bytes() == before
