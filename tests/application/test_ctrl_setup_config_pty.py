import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.cli_ctrl import main
from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent, CtrlState
from relay_engine.infrastructure.config_capture import ConfigurationCapture, capture_configuration
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_foreground import operation_reservation
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.application.ctrl_console_fixture import invoke
from tests.application.ctrl_reload_fixture import running
from tests.application.ctrl_start_fixture import prepared_launch
from tests.application.test_ctrl_repair_pty import repair_process
from tests.application.test_ctrl_setup_config import configuration
from tests.application.test_ctrl_setup_repair import Consent, TerminalOutput


def test_starts_one_provider_free_launch_when_new_db_parent_is_accepted(tmp_path: Path) -> None:
    # Given the actual one-shot controller, existing controller files and a missing DB parent.
    config = configuration(tmp_path)
    with open_ctrl_files(tmp_path) as files:
        try:
            with repair_process(tmp_path, ('start', '-c', str(config),
                                           '--wait-seconds', '15')) as terminal:
                preview = terminal.until(b'Apply this repair? [y/N]: ')
                lines = preview.decode().splitlines()
                assert json.loads(lines[0])['diagnostic']['resource']['path'] == 'data'
                actions = json.loads(lines[1])['repair_preview']['actions']
                assert [(item['operation'], item['path']) for item in actions] == [
                    ('mkdir', 'data'),
                ]
                assert b'mkdir data: missing -> 0700' in preview
                assert not (tmp_path / 'data').exists()
                # When exact consent repairs the parent before original provider-free startup.
                terminal.send(b'y\r')
                terminal.until(b'"ready": true')
                assert terminal.process.wait(timeout=20) == 0
            # Then a single real managed launch owns the new database and reaches Ready.
            state = files.read(CtrlState)
            assert state is not None
            child = files.read(CtrlChild, launch_id=state.launch_id)
            assert child is not None and child.status == 'ready'
            assert len(tuple((tmp_path / 'runtime/notify_bot_ctrl/launches').iterdir())) == 1
            assert (tmp_path / 'data/inbox.db').is_file()
        finally:
            assert invoke(tmp_path, 'stop', '--wait-seconds', '15').returncode == 0


def test_preserves_old_runtime_when_reload_repair_admission_is_busy(tmp_path: Path) -> None:
    # Given a real active launch and a registered Matrix identity whose root is missing.
    configuration(tmp_path)
    with open_ctrl_files(tmp_path) as files, running(files) as (processes, old):
        intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
        assert intent is not None
        candidate = tmp_path / 'candidate.yaml'
        candidate.write_text(Path(intent.config_path).read_text() + 'matrix: {}\nclients:\n'
                             '  - {id: "7", plugin: matrix_e2ee, enabled: false}\n')
        with repair_process(tmp_path, ('reload', '-c', str(candidate))) as terminal:
            # When the existing live reservation prevents repair admission before dispatch.
            terminal.until(b'"os_cause": "busy"')
            terminal.until(b'\n')
            assert terminal.process.wait(timeout=15) == 1
            assert b'Apply this repair?' not in terminal.raw
            reports = [json.loads(line) for line in terminal.raw.decode().splitlines()]
            for report in reports:
                diagnostic = report['diagnostic']
                assert diagnostic['stage'] == 'reload_before_stop'
                assert diagnostic['effects']['stop_request_written'] is False
                assert diagnostic['effects']['replacement_started'] is False
                assert 'previous_stopped' not in diagnostic['effects']
        # Then old admission/state remain intact and no stop request or Matrix root appears.
        with processes.open(old.state.launch_id) as handle:
            assert handle.wait(0) is None
        assert files.read(CtrlState) == old.state
        assert not (tmp_path / 'runtime/matrix').exists()
        assert not (tmp_path / 'runtime/notify_bot_ctrl/launches'
                    / old.state.launch_id / 'stop-request.json').exists()


def test_observes_original_launch_when_active_start_config_has_become_invalid(
    tmp_path: Path,
) -> None:
    # Given an existing Ready launch whose recorded configuration is now invalid.
    configuration(tmp_path)
    with open_ctrl_files(tmp_path) as files, running(files) as (_, old):
        intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
        assert intent is not None
        Path(intent.config_path).write_text('{invalid CANARY')
        # When repeating start for the same bound path through the actual entrypoint.
        result = invoke(tmp_path, 'start', '-c', intent.config_path, '--wait-seconds', '10')
        # Then it only observes the original child without parsing YAML or repairing directories.
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)['launch_id'] == old.state.launch_id
        assert result.stderr == ''
        assert files.read(CtrlState) == old.state
        with CtrlProcesses(files).open(old.state.launch_id) as handle:
            assert handle.wait(0) is None


def test_cancels_before_old_stop_when_reload_capture_changes_during_preparation(
    tmp_path: Path,
) -> None:
    # Given a live original launch and a candidate changing during structural capture.
    configuration(tmp_path)
    with open_ctrl_files(tmp_path) as files, running(files) as (processes, old):
        intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
        assert intent is not None
        candidate = tmp_path / 'candidate.yaml'
        candidate.write_text(Path(intent.config_path).read_text())

        def capture(path: Path) -> ConfigurationCapture:
            captured = capture_configuration(path)
            candidate.write_text('{changed CANARY')
            return captured

        errors = TerminalOutput()
        with (patch('sys.stderr', errors),
              patch('relay_engine.application.ctrl_setup_config.capture_configuration', capture)):
            # When the exact captured config fails its digest guard before lifecycle dispatch.
            result = main(('--workspace', str(tmp_path), 'reload', '-c', str(candidate)))
        # Then no stop request or state publication affects the original live launch.
        assert result == 1
        assert 'record_binding_mismatch' in errors.getvalue()
        assert 'CANARY' not in errors.getvalue()
        assert files.read(CtrlState) == old.state
        assert not (tmp_path / 'runtime/notify_bot_ctrl/launches'
                    / old.state.launch_id / 'stop-request.json').exists()
        with processes.open(old.state.launch_id) as handle:
            assert handle.wait(0) is None


def test_refuses_recreation_when_recorded_database_parent_is_lost(tmp_path: Path) -> None:
    # Given a recorded historical binding whose directory has disappeared after an exited launch.
    configuration(tmp_path)
    parent = tmp_path / 'data'
    parent.mkdir(mode=0o700)
    with open_ctrl_files(tmp_path) as files:
        intent = prepared_launch(files, database=parent / 'inbox.db')
        state = files.read(CtrlState)
        assert state is not None
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            files.write(state.model_copy(update={'phase': 'exited'}), lock)
        parent.rmdir()
        errors = TerminalOutput()
        with patch('sys.stdin', Consent()), patch('sys.stderr', errors):
            # When a new start would otherwise recreate that recorded DB parent.
            result = main(('--workspace', str(tmp_path), 'start', '-c', intent.config_path))
        # Then history and recorded inode evidence prevent initialization before any new launch.
        assert result == 1
        assert not parent.exists()
        assert '"repair_preview"' not in errors.getvalue()
        assert len(tuple((tmp_path / 'runtime/notify_bot_ctrl/launches').iterdir())) == 1


def test_blocks_reload_when_configuration_changes_inside_operation_admission(
    tmp_path: Path,
) -> None:
    # Given a live original launch and a valid candidate changed as reload admission enters.
    configuration(tmp_path)
    with open_ctrl_files(tmp_path) as files, running(files) as (processes, old):
        intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
        assert intent is not None
        candidate = tmp_path / 'candidate.yaml'
        candidate.write_text(Path(intent.config_path).read_text())

        @contextmanager
        def admission(store: CtrlFiles) -> Iterator[int]:
            with operation_reservation(store) as descriptor:
                candidate.write_text(candidate.read_text() + '# changed during admission\n')
                yield descriptor

        errors = TerminalOutput()
        with (patch('sys.stderr', errors),
              patch('relay_engine.application.ctrl_command_lifecycle.operation_reservation',
                    admission),
              patch('relay_engine.application.ctrl_command_lifecycle.ManagedReload.reload',
                    side_effect=AssertionError('reload reached changed configuration')) as reload):
            # When the actual lifecycle command acquires its operation reservation.
            result = main(('--workspace', str(tmp_path), 'reload', '-c', str(candidate)))
        # Then the continuation guard stops before reload, state publication or old shutdown.
        assert result == 1
        reload.assert_not_called()
        assert 'record_binding_mismatch' in errors.getvalue()
        assert files.read(CtrlState) == old.state
        assert not (tmp_path / 'runtime/notify_bot_ctrl/launches'
                    / old.state.launch_id / 'stop-request.json').exists()
        with processes.open(old.state.launch_id) as handle:
            assert handle.wait(0) is None


@pytest.mark.parametrize('damage', ['missing', 'unreadable'])
def test_reports_config_filesystem_cause_when_public_start_cannot_read_config(
    tmp_path: Path, damage: Literal['missing', 'unreadable'],
) -> None:
    # Given an absent or unreadable configuration at the actual public CLI boundary.
    config = configuration(tmp_path)
    mode = config.stat().st_mode & 0o777
    match damage:
        case 'missing':
            config.unlink()
            expected = ('path_missing', 'not_found')
        case 'unreadable':
            config.chmod(0o000)
            expected = ('filesystem_failed', 'permission_denied')
        case unreachable:
            assert_never(unreachable)
    try:
        # When startup hashes its selected input before structural configuration capture.
        result = invoke(tmp_path, 'start', '-c', config.name)
    finally:
        match damage:
            case 'unreadable':
                config.chmod(mode)
            case 'missing':
                pass
            case unreachable_cleanup:
                assert_never(unreachable_cleanup)
    # Then a bounded diagnostic preserves the exact OS cause without repair or child effects.
    assert result.returncode == 1
    diagnostic = json.loads(result.stderr)['diagnostic']
    assert diagnostic['resource']['kind'] == 'config_file'
    assert diagnostic['operation'] == 'open'
    assert (diagnostic['code'], diagnostic['os_cause']) == expected
    assert 'Traceback' not in result.stdout + result.stderr
    assert not (tmp_path / 'data').exists()


@pytest.mark.parametrize('during_consent', [True, False])
def test_annotates_printed_failure_when_reload_setup_cannot_continue(
    tmp_path: Path, during_consent: bool,
) -> None:
    # Given a historical DB binding requiring mode repair, with no active reservation owner.
    configuration(tmp_path)
    parent = tmp_path / 'data'
    parent.mkdir(mode=0o700)
    with open_ctrl_files(tmp_path) as files:
        intent = prepared_launch(files, database=parent / 'inbox.db')
        config = Path(intent.config_path)
        parent.chmod(0o755)

        def change_config() -> None:
            config.write_text(config.read_text() + '# changed setup selection\n')

        @contextmanager
        def admission(store: CtrlFiles) -> Iterator[int]:
            with operation_reservation(store) as descriptor:
                if not during_consent:
                    change_config()
                yield descriptor

        consent = Consent(change_config) if during_consent else Consent()
        errors = TerminalOutput()
        with (patch('sys.stdin', consent), patch('sys.stderr', errors),
              patch('relay_engine.application.ctrl_command_lifecycle.operation_reservation',
                    admission),
              patch('relay_engine.application.ctrl_command_lifecycle.ManagedReload.reload',
                    side_effect=AssertionError('reload reached failed setup')) as reload):
            # When the captured configuration changes during consent or final continuation.
            result = main(('--workspace', str(tmp_path), 'reload', '-c', str(config)))
        # Then both the initial probe and final receipt report no requested reload stop.
        assert result == 1
        reload.assert_not_called()
        reports = [json.loads(line) for line in errors.getvalue().splitlines()
                   if line.startswith('{')]
        diagnostics = [report['diagnostic'] for report in reports if 'diagnostic' in report]
        assert len(diagnostics) == 2
        assert diagnostics[0]['code'] == 'path_mode_mismatch'
        assert diagnostics[0]['detail']['actual_mode'] == 0o755
        assert diagnostics[-1]['code'] == 'record_binding_mismatch'
        for diagnostic in diagnostics:
            assert diagnostic['stage'] == 'reload_before_stop'
            assert diagnostic['effects']['stop_request_written'] is False
            assert diagnostic['effects']['replacement_started'] is False
            assert 'previous_stopped' not in diagnostic['effects']
