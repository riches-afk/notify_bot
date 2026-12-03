import json
from pathlib import Path
from unittest.mock import patch

import anyio
import pytest

from relay_engine.application.ctrl_command_lifecycle import CommandLifecycle
from relay_engine.application.ctrl_forwarding import SessionSelection
from relay_engine.application.ctrl_syntax import LocalArguments
from relay_engine.cli_ctrl import main
from relay_engine.domain.cli_diagnostics import ConfigurationReason
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.application.ctrl_start_fixture import minimal_config, prepared_launch


@pytest.mark.parametrize('case', [
    (ConfigurationError('yaml', ConfigurationReason.YAML_INVALID), 'configuration',
     {'code': 'configuration_invalid', 'field': 'yaml', 'reason': 'invalid or unsafe YAML'}),
    (ConfigurationError('config', ConfigurationReason.YAML_INVALID), 'configuration',
     {'code': 'configuration_details_unavailable'}),
    (ValueConstraintError('https://private.invalid/CANARY\x1b[31m'), 'value',
     {'code': 'settings_invalid'}),
    (StorageError('corrupt'), 'storage', {'code': 'storage_failed', 'category': 'corrupt'}),
])
def test_reports_safe_details_when_controller_boundary_receives_known_failure(
    case: tuple[ConfigurationError | ValueConstraintError | StorageError, str, dict[str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a known safe field/reason pair, a mismatched pair, or a private error argument.
    failure, category, detail = case
    failure.args = ('https://private.invalid/CANARY\x1b[31m',)
    # When the actual controller parser and top-level handler receive the typed fault.
    with patch('relay_engine.application.ctrl_entrypoint.open_setup_files', side_effect=failure):
        status = main(('settings', 'show'))
    # Then category/status/stream stay stable and the shared allowlist alone determines details.
    output = capsys.readouterr()
    report = json.loads(output.err)
    assert status == 1 and output.out == ''
    assert report['result'] == 'failed' and report['category'] == category
    assert report['diagnostic']['detail'] == detail
    assert 'CANARY' not in output.err and 'Traceback' not in output.err


def test_propagates_storage_when_external_process_status_reads_corrupt_database(
    tmp_path: Path,
) -> None:
    # Given selected local configuration and a genuinely corrupt database, without a launch.
    with open_ctrl_files(tmp_path, create=True) as files:
        config = minimal_config(tmp_path)
        database = tmp_path / 'runtime/inbox.db'
        database.write_bytes(b'corrupt SQLite CANARY')
        database.chmod(0o600)
        commands = CommandLifecycle(files, CtrlProcesses(files), SessionSelection(config))
        # When the application command observes external state.
        with pytest.raises(StorageError):
            anyio.run(commands.execute, 'process_status', LocalArguments())
        # Then corruption cannot be returned as an ordinary unknown process observation.


def test_reports_storage_safely_when_real_process_status_reads_corrupt_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given the real one-shot controller surface and corrupt existing SQLite bytes.
    with open_ctrl_files(tmp_path, create=True):
        config = minimal_config(tmp_path)
        database = tmp_path / 'runtime/inbox.db'
        database.write_bytes(b'corrupt SQLite CANARY')
        database.chmod(0o600)
    # When the error reaches the actual outer user boundary.
    status = main(('--workspace', str(tmp_path), '-c', str(config), 'process', 'status'))
    # Then return safe structured failure on stderr rather than pending stdout or a traceback.
    output = capsys.readouterr()
    report = json.loads(output.err)
    assert status == 1 and output.out == ''
    assert report['category'] == 'storage'
    assert report['diagnostic']['code'] == 'storage_failed'
    assert 'CANARY' not in output.err and 'Traceback' not in output.err


def test_propagates_gap_diagnostic_when_real_process_status_reports_pending(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a valid launch record and a held reservation, with no registered child or output.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        with files.lock('reservation', launch_id=intent.launch_id):
            # When the real command observes the launch through its public report path.
            status = main(('--workspace', str(tmp_path), 'process', 'status'))
        # Then retain uncertainty, safe observed facts and a reference without claiming existence.
        output = capsys.readouterr()
        report = json.loads(output.out)
        assert status == 1 and output.err == ''
        assert report['process'] == 'unknown' and report['exit_code'] == 'unknown'
        assert report['diagnostic']['code'] == 'process_registration_missing'
        assert report['diagnostic']['effects']['reservation_released'] is False
        assert report['log_reference'] == {
            'kind': 'log_file',
            'path': f'runtime/notify_bot_ctrl/launches/{intent.launch_id}/output.log',
        }


def test_reports_owned_exit_when_real_child_fails_before_runtime_startup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given valid local preflight whose engine log cannot be opened by the actual child.
    with open_ctrl_files(tmp_path, create=True):
        config = minimal_config(tmp_path)
        config.write_text('schema_version: 1\nengine: {log_file: CANARY/engine.log}\n'
                          'storage: {sqlite_path: runtime/inbox.db}\n')
    # When the real parent waits for the owned production child to physically exit.
    status = main(('--workspace', str(tmp_path), 'start', '-c', str(config),
                   '--wait-seconds', '15'))
    # Then report only actual exit status and a log reference, never the child's specific cause.
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert status == 1 and output.err == ''
    assert report['process'] == 'exited' and report['exit_code'] == 1
    assert report['physical_exit'] and report['reservation_released']
    assert report['diagnostic']['detail'] == {'code': 'process_exited', 'exit_code': 1}
    assert report['log_reference']['path'].endswith(f"/{report['launch_id']}/output.log")
    assert 'CANARY' not in output.out
