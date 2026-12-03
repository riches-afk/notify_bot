import json
from pathlib import Path
from unittest.mock import patch

import anyio
import pytest

from relay_engine.application.ctrl_command_reports import command_failure, print_reload_report
from relay_engine.application.ctrl_lifecycle import LifecycleResult
from relay_engine.application.ctrl_reload import ManagedReload, ReloadRequest, ReloadResult
from relay_engine.application.ctrl_start import StartResult
from relay_engine.domain.cli_diagnostics import ConfigurationReason
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    DiagnosticResource,
    ObservationDetail,
    ObservedEffects,
)
from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from tests.application.ctrl_start_fixture import prepared_launch
from tests.application.ctrl_stop_fixture import ready_gate


def test_keeps_safe_config_reason_when_reload_metadata_reaches_central_reporter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a safe field/reason pair and a private exception argument at replacement preflight.
    failure = ConfigurationError('yaml', ConfigurationReason.YAML_INVALID)
    failure.args = ('https://private.invalid/CANARY\x1b[31m',)
    original_text = str(failure)
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        # When the same configuration exception crosses reload and its central reporting boundary.
        with (patch('relay_engine.application.ctrl_reload.prepare_start', side_effect=failure),
              pytest.raises(ConfigurationError) as raised):
            anyio.run(ManagedReload(files, gate.starter.processes).reload, ReloadRequest())
        status = command_failure(raised.value)
    # Then metadata augments the existing sanitizer without losing the original exception contract.
    output = capsys.readouterr()
    report = json.loads(output.err)
    assert status == 1 and output.out == '' and raised.value is failure
    assert str(failure) == original_text
    diagnostic = report['diagnostic']
    assert diagnostic['detail']['reason'] == 'invalid or unsafe YAML'
    assert diagnostic['stage'] == 'reload_before_stop'
    assert diagnostic['effects']['stop_request_written'] is False
    assert diagnostic['effects']['replacement_started'] is False
    assert 'CANARY' not in output.err and 'Traceback' not in output.err


@pytest.mark.parametrize('replacement_ready', [None, False, True])
def test_retains_diagnosis_when_reload_reports_ready_or_pending_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], replacement_ready: bool | None,
) -> None:
    # Given public result values carrying a diagnosis, including ready evidence at either boundary.
    with open_ctrl_files(tmp_path, create=True) as files:
        prepared_launch(files)
        state = files.read(CtrlState)
        assert state is not None
        diagnostic = CtrlDiagnostic(
            stage='readiness', operation='observe', resource=DiagnosticResource(kind='observation'),
            detail=ObservationDetail(code='observation_stale', age_ms=9000, budget_ms=1000),
            effects=ObservedEffects(replacement_started=replacement_ready is not None),
        )
        previous = LifecycleResult(state, 'running', ready=True, diagnostic=diagnostic)
        replacement = (None if replacement_ready is None else
                       StartResult(state, ready=replacement_ready, diagnostic=diagnostic))
        # When the existing reload JSON renderer emits the result.
        status = print_reload_report(ReloadResult(previous, replacement, action='wait'))
    # Then both the selected report and the nested previous report retain their diagnosis.
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert status == (0 if replacement_ready else 1) and output.err == ''
    assert report['diagnostic']['code'] == 'observation_stale'
    assert report['previous']['diagnostic']['detail']['age_ms'] == 9000
