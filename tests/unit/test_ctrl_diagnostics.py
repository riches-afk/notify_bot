from __future__ import annotations

import errno
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, assert_never
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from relay_engine.application.ctrl_command_reports import ProcessReport, print_process_report
from relay_engine.cli_ctrl import main
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.models import JsonValue

if TYPE_CHECKING:
    from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic


class SentinelCtrlError(CtrlError):
    def __bool__(self) -> bool:
        return False

    def __str__(self) -> str:
        raise AssertionError('raw controller formatting must not run')


class SentinelProcessError(ProcessError):
    def __bool__(self) -> bool:
        return False

    def __str__(self) -> str:
        raise AssertionError('raw process formatting must not run')


def diagnostic() -> CtrlDiagnostic:
    from relay_engine.domain.ctrl_diagnostics import (
        CtrlDiagnostic,
        DiagnosticResource,
        FilesystemDetail,
        ObservedEffects,
    )

    return CtrlDiagnostic(
        stage='settings', operation='open',
        resource=DiagnosticResource(kind='settings_record', path='controller/settings.json'),
        detail=FilesystemDetail(code='path_mode_mismatch', expected_mode=0o600, actual_mode=0o644),
        effects=ObservedEffects(child_spawned=False), next_action='inspect_permissions',
    )


@pytest.mark.parametrize('case', [
    (CtrlError('ownership'), 'ownership', 'controller operation failed: ownership'),
    (ProcessError('spawn'), 'process_spawn', 'controller process failed: spawn'),
])
def test_preserves_legacy_error_when_diagnostic_is_omitted(
    case: tuple[CtrlError | ProcessError, str, str], capsys: pytest.CaptureFixture[str],
) -> None:
    # Given an old positional constructor and private inherited exception arguments.
    error, category, text = case
    error.args = ('https://private.invalid/CANARY\x1b[31m',)
    # When the actual CLI handles the exception at its resource boundary.
    with patch('relay_engine.application.ctrl_entrypoint.open_ctrl_files', side_effect=error):
        result = main(('settings', 'show'))
    # Then legacy formatting, status, stream and field presence remain unchanged.
    output = capsys.readouterr()
    report = json.loads(output.err)
    assert result == 1 and output.out == ''
    assert str(error) == text
    assert error.diagnostic is None
    assert set(report) == {'result', 'category', 'next_action'}
    assert (report['result'], report['category']) == ('failed', category)
    assert 'CANARY' not in output.err


@pytest.mark.parametrize('error', [CtrlError('record'), ProcessError('wait')])
def test_accepts_none_when_optional_diagnostic_is_explicit(error: CtrlError | ProcessError) -> None:
    # Given an existing category supplied to either public exception constructor.
    # When explicitly declining diagnostic context; Then the keyword is supported.
    match error:
        case CtrlError(category=category):
            assert CtrlError(category, diagnostic=None).diagnostic is None
        case ProcessError(category=category):
            assert ProcessError(category, diagnostic=None).diagnostic is None
        case unreachable:
            assert_never(unreachable)


@pytest.mark.parametrize('error,category', [
    (SentinelCtrlError('ownership'), 'ownership'), (SentinelProcessError('spawn'), 'process_spawn'),
])
def test_reports_safe_context_when_cli_receives_attached_diagnostic(
    error: CtrlError | ProcessError, category: str, capsys: pytest.CaptureFixture[str],
) -> None:
    from relay_engine.application.ctrl_diagnostics import enrich_error

    # Given a typed diagnosis and a stage-specific action different from category fallback.
    enrich_error(error, diagnostic())
    error.args = ('https://private.invalid/CANARY\x1b[31m',)
    # When the real parser, exception handler and central reporter execute.
    with patch('relay_engine.application.ctrl_entrypoint.open_ctrl_files', side_effect=error):
        result = main(('settings', 'show'))
    # Then only safe observed context is added on stderr, retaining the old failure contract.
    output = capsys.readouterr()
    report = json.loads(output.err)
    assert result == 1 and output.out == ''
    assert (report['result'], report['category']) == ('failed', category)
    assert report['next_action'] == 'inspect private ownership, modes and links; preserve files'
    context = report['diagnostic']
    assert (context['code'], context['stage'], context['operation']) == (
        'path_mode_mismatch', 'settings', 'open',
    )
    assert context['resource'] == {'kind': 'settings_record', 'path': 'controller/settings.json'}
    assert context['detail']['actual_mode'] == 0o644
    assert context['effects'] == {'child_spawned': False}
    assert 'os_cause' not in context and 'CANARY' not in output.err


@pytest.mark.parametrize('field,value', [
    ('stage', 'https://private.invalid/CANARY'), ('operation', 'CANARY\x1b[31m'),
    ('resource', {'kind': 'settings_record', 'path': '/private/CANARY'}),
    ('resource', {'kind': 'settings_record', 'path': '../CANARY'}),
    ('resource', {'kind': 'settings_record', 'path': 'https://host/CANARY'}),
    ('resource', {'kind': 'settings_record', 'path': 'controller/./settings.json'}),
    ('resource', {'kind': 'settings_record', 'path': 'controller/\x1bCANARY'}),
    ('resource', {'kind': 'settings_record', 'path': 'x' * 513}),
    ('detail', {'code': 'path_mode_mismatch', 'actual_mode': True}),
    ('detail', {'code': 'path_mode_mismatch', 'actual_mode': 0o10000}),
    ('detail', {'code': 'record_invalid_json', 'actual_mode': 0o600}),
    ('detail', {'code': 'process_spawn_failed', 'pid': 2**31}),
    ('detail', {'code': 'observation_stale', 'age_ms': -1}),
    ('detail', {'code': 'unregistered_CANARY'}), ('os_cause', 'private OS message CANARY'),
    ('effects', {'child_spawned': 'false'}), ('effects', {'unobserved': True}),
    ('next_action', 'echo CANARY'), ('context', {'secret': 'CANARY'}), ('CANARY', 'private'),
])
def test_rejects_unsafe_context_when_diagnostic_crosses_output_boundary(
    field: str, value: JsonValue,
) -> None:
    from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic

    # Given invalid or private data supplied to the diagnostic output boundary.
    raw = diagnostic().model_dump(mode='json') | {field: value}
    # When parsing; Then reject without echoing input in the validation message.
    with pytest.raises(ValidationError) as raised:
        CtrlDiagnostic.model_validate(raw)
    assert 'CANARY' not in str(raised.value)


def test_keeps_nested_values_immutable_when_context_has_been_validated() -> None:
    # Given a validated diagnostic with typed nested details.
    context = diagnostic()
    # When a caller tries to change observed effects; Then no shared value can be mutated.
    with pytest.raises(ValidationError):
        context.effects.child_spawned = True


@pytest.mark.parametrize('number,expected', [
    (errno.EACCES, 'permission_denied'), (errno.ENOENT, 'not_found'),
    (errno.ENOTDIR, 'not_directory'), (errno.ENOSPC, 'no_space'),
    (errno.ESRCH, 'process_missing'), (None, 'unknown'), (99999, 'unknown'),
])
def test_normalizes_cause_when_os_exception_contains_private_text(
    number: int | None, expected: str,
) -> None:
    from relay_engine.domain.ctrl_diagnostics import normalize_os_cause

    class PrivateOsError(OSError):
        def __str__(self) -> str:
            raise AssertionError('raw OS formatting must not run')

    # Given a real OS exception with a secret filename and a formatting sentinel.
    error = PrivateOsError(number, 'CANARY', '/private/CANARY')
    # When normalizing; Then only observed errno determines the closed safe cause.
    assert normalize_os_cause(error) == expected


@pytest.mark.parametrize('error', [
    SentinelCtrlError('publication'), SentinelProcessError('signal'),
])
def test_preserves_exception_identity_when_context_is_enriched_and_unwound(
    error: CtrlError | ProcessError,
) -> None:
    from relay_engine.application.ctrl_diagnostics import enrich_error

    @contextmanager
    def scope() -> Iterator[None]:
        yield

    # Given an existing exception and diagnosis at a resource boundary.
    context = diagnostic()
    # When enriching and letting contextlib restore its traceback.
    with pytest.raises(type(error)) as raised, scope():
        raise enrich_error(error, context)
    # Then enrichment and traceback restoration preserve the exact exception and first diagnosis.
    assert raised.value is error and error.diagnostic is context
    assert enrich_error(error, diagnostic()) is error and error.diagnostic is context


@pytest.mark.parametrize('detail', [
    {'code': 'record_version_unsupported', 'observed_version': 1},
    {'code': 'process_wait_failed', 'pid': 123, 'exit_code': -15},
    {'code': 'observation_deadline', 'phase': 'stopping', 'budget_ms': 1000},
])
def test_reports_family_details_when_typed_evidence_is_attached(
    detail: dict[str, JsonValue], capsys: pytest.CaptureFixture[str],
) -> None:
    from relay_engine.application.ctrl_command_reports import command_failure
    from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic

    # Given bounded evidence from each non-filesystem diagnostic family.
    context = CtrlDiagnostic.model_validate(diagnostic().model_dump() | {'detail': detail})
    # When reporting; Then the discriminator retains the family-specific evidence.
    assert command_failure(CtrlError('record', diagnostic=context)) == 1
    assert json.loads(capsys.readouterr().err)['diagnostic']['detail'] == detail


def test_propagates_sentinel_when_cli_encounters_unexpected_fault() -> None:
    # Given an unexpected exception at the resource boundary.
    error = RuntimeError('private sentinel')
    # When invoking the real CLI; Then the new reporter does not swallow or replace it.
    with (patch('relay_engine.application.ctrl_entrypoint.open_ctrl_files', side_effect=error),
          pytest.raises(RuntimeError) as raised):
        main(('settings', 'show'))
    assert raised.value is error


def test_avoids_invented_cause_when_generic_diagnostic_has_no_observations(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from relay_engine.application.ctrl_command_reports import command_failure
    from relay_engine.domain.ctrl_diagnostics import (
        CtrlDiagnostic,
        DiagnosticResource,
        RecordDetail,
    )

    # Given a record validation failure without OS evidence or observed effects.
    context = CtrlDiagnostic(
        stage='settings', operation='validate', resource=DiagnosticResource(kind='settings_record'),
        detail=RecordDetail(code='record_invalid_schema'),
    )
    # When the central reporter handles it; Then unknown cause/effects remain unclaimed.
    assert command_failure(CtrlError('record', diagnostic=context)) == 1
    report = json.loads(capsys.readouterr().err)
    assert report['diagnostic']['effects'] == {}
    assert 'os_cause' not in report['diagnostic']
    assert report['next_action'] == (
        'preserve controller records; inspect metadata version and provenance'
    )


@pytest.mark.parametrize('ready,expected', [(False, 1), (True, 0)])
def test_preserves_process_report_wire_contract_when_diagnostic_is_absent(
    ready: bool, expected: int, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given the existing public ProcessReport positional constructor.
    report = ProcessReport('running', 'launch-1', ready)
    # When printing it; Then old fields, defaults, status and stdout placement are retained.
    assert print_process_report(report) == expected
    output = capsys.readouterr()
    assert output.err == ''
    assert json.loads(output.out) == {
        'process': 'running', 'launch_id': 'launch-1', 'ready': ready, 'stopped': False,
        'physical_exit': False, 'reservation_released': False, 'exit_code': 'unknown',
        'next_action': None,
    }
