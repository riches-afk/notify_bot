import json
from pathlib import Path
from typing import Final
from unittest.mock import patch

import anyio
import pytest

from relay_engine.cli_ctrl import main
from relay_engine.domain.models import JsonValue
from relay_engine.domain.runtime_status import RuntimePhase, RuntimeSnapshot, TelemetrySample
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.runtime_identity import database_identity
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_maintenance import migrate_database
from tests.application.ctrl_start_fixture import minimal_config

_UNKNOWN: Final[dict[str, JsonValue]] = {
    'process': 'unknown', 'launch_id': None, 'ready': False, 'stopped': False,
    'physical_exit': False, 'reservation_released': False, 'exit_code': 'unknown',
    'next_action': 'check selected config with status',
}


@pytest.mark.parametrize('case', [
    (None, 'config', 'configuration file could not be read'),
    ('schema_version: [https://private.invalid/CANARY\x1b[31m',
     'yaml', 'invalid or unsafe YAML'),
    ('schema_version: CANARY\n', 'config', 'invalid base configuration'),
    ('schema_version: 1\nstorage: {sqlite_path: "file:CANARY?secret=private"}\n',
     'storage.sqlite_path', 'a local database file path is required'),
])
def test_reports_configuration_reason_when_external_status_cannot_read_selected_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: tuple[str | None, str, str],
) -> None:
    # Given an absent or invalid real configuration, with private input in failure cases.
    text, field, reason = case
    with open_ctrl_files(tmp_path, create=True):
        config = tmp_path / 'runtime/config.yaml'
        if text is not None:
            config.write_text(text, encoding='utf-8')
    before = set(tmp_path.rglob('*'))
    # When the real controller observes an external process without managed state.
    status = main(('--workspace', str(tmp_path), '-c', str(config), 'process', 'status'))
    # Then retain the unknown stdout contract and report only the audited reason on stderr.
    output = capsys.readouterr()
    assert status == 1 and json.loads(output.out) == _UNKNOWN
    failure = json.loads(output.err)
    assert failure['result'] == 'failed' and failure['category'] == 'configuration'
    assert failure['diagnostic']['detail'] == {
        'code': 'configuration_invalid', 'field': field, 'reason': reason,
    }
    assert 'CANARY' not in output.out + output.err and 'Traceback' not in output.err
    assert set(tmp_path.rglob('*')) == before


@pytest.mark.parametrize('reference', ['runtime/inbox.db', 'absolute',
                                       'runtime/private?CANARY.db', '../CANARY.db'])
def test_reports_missing_database_when_external_status_has_no_configured_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], reference: str,
) -> None:
    # Given a selected database that does not exist, including unsafe display references.
    with open_ctrl_files(tmp_path, create=True):
        config = minimal_config(tmp_path)
        selected = str(tmp_path / 'runtime/inbox.db') if reference == 'absolute' else reference
        config.write_text(f'schema_version: 1\nstorage: {{sqlite_path: "{selected}"}}\n')
    before = set(tmp_path.rglob('*'))
    # When process status inspects the existing parent without opening or creating SQLite.
    status = main(('--workspace', str(tmp_path), '-c', str(config), 'process', 'status'))
    # Then only actual absence is diagnosed, without exposing unsafe paths or proving exit.
    output = capsys.readouterr()
    report = json.loads(output.out)
    diagnostic = report.pop('diagnostic')
    assert status == 1 and output.err == '' and report == _UNKNOWN
    expected_resource = ({'kind': 'database', 'path': 'runtime/inbox.db'}
                         if reference in ('runtime/inbox.db', 'absolute') else {'kind': 'database'})
    assert diagnostic['resource'] == expected_resource
    assert diagnostic['detail'] == {
        'code': 'path_missing', 'expected_kind': 'regular', 'actual_kind': 'missing',
    }
    assert diagnostic['stage'] == 'observation' and diagnostic['operation'] == 'stat'
    assert 'CANARY' not in output.out and str(tmp_path) not in output.out
    assert set(tmp_path.rglob('*')) == before


@pytest.mark.parametrize('corrupt', [False, True])
def test_reports_unavailable_observation_when_external_snapshot_is_missing_or_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], corrupt: bool,
) -> None:
    # Given readable durable storage, with either no sidecar or undecodable private bytes.
    with open_ctrl_files(tmp_path, create=True):
        config = minimal_config(tmp_path)
    database = tmp_path / 'runtime/inbox.db'
    anyio.run(migrate_database, SqliteSettings(database))
    sidecar = database.parent / '.inbox.db.runtime'
    if corrupt:
        sidecar.mkdir(mode=0o700)
        snapshot = sidecar / 'snapshot.json'
        snapshot.write_bytes(b'https://private.invalid/CANARY\x1b[31m')
        snapshot.chmod(0o600)
    # When the public status command reads the real database and optional observation.
    status = main(('--workspace', str(tmp_path), '-c', str(config), 'process', 'status'))
    # Then missing/invalid evidence remains unknown, with no invented cause or provider result.
    output = capsys.readouterr()
    report = json.loads(output.out)
    diagnostic = report.pop('diagnostic')
    assert status == 1 and output.err == ''
    assert report == {**_UNKNOWN,
                      'next_action': 'use status to inspect database observations'}
    assert diagnostic['detail'] == {'code': 'observation_unavailable'}
    assert diagnostic['resource'] == {'kind': 'observation'}
    assert diagnostic['stage'] == 'observation'
    assert 'CANARY' not in output.out and 'provider_health' not in output.out
    assert corrupt or not sidecar.exists()


@pytest.mark.parametrize('case', [
    ('running', -1, False, 'observation_inconsistent'),
    ('running', 0, True, None),
    ('running', 15_000_000_000, True, None),
    ('running', 15_000_000_001, False, 'observation_stale'),
    ('starting', 0, False, 'readiness_pending'),
    ('stopping', 0, False, 'readiness_pending'),
    ('stopped', 0, False, 'readiness_pending'),
    ('failed', 0, False, 'readiness_pending'),
])
def test_reports_exact_observation_reason_when_external_runtime_is_not_ready(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
    case: tuple[RuntimePhase, int, bool, str | None],
) -> None:
    phase, age, ready, code = case

    async def scenario() -> int:
        # Given an authentic same-process snapshot with controlled phase and exact sample age.
        with open_ctrl_files(tmp_path, create=True):
            config = minimal_config(tmp_path)
        database = tmp_path / 'runtime/inbox.db'
        await migrate_database(SqliteSettings(database))
        async with open_runtime_owner(database) as owner:
            sampled = 100_000_000_000
            await owner.publish(RuntimeSnapshot(
                1, owner.run_id, owner.identity, await database_identity(database),
                'a' * 64, phase, 1, sampled, TelemetrySample(1, (), ()),
            ))
            # When the actual command samples the clock once, before any later boundary crossing.
            with patch('relay_engine.application.operations.clock_gettime_ns',
                       side_effect=(sampled + age, sampled + 60_000_000_000)):
                return await anyio.to_thread.run_sync(main, (
                    '--workspace', str(tmp_path), '-c', str(config), 'process', 'status',
                ))

    status = anyio.run(scenario)
    # Then preserve external process fields and use the original nanosecond freshness decision.
    output = capsys.readouterr()
    report = json.loads(output.out)
    diagnostic = report.pop('diagnostic', None)
    assert status == (0 if ready else 1) and output.err == ''
    assert report == {**_UNKNOWN, 'process': 'external', 'ready': ready,
                      'next_action': 'manage the external Runtime through its original owner'}
    if code is None:
        assert diagnostic is None
    else:
        assert diagnostic['code'] == code
        assert diagnostic['stage'] == 'observation'
        assert diagnostic['resource'] == {'kind': 'observation'}
        if age != 0:
            assert diagnostic['detail'] == {
                'code': code, 'budget_ms': 15_000,
                **({'age_ms': age // 1_000_000} if age > 0 else {}),
            }
