import errno
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_commands import CommandParsers, ControllerCommands
from relay_engine.cli_ctrl import _legacy, main
from relay_engine.domain.ctrl_commands import find_command
from relay_engine.domain.ctrl_state import CtrlSettings
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_foreground import operation_reservation
from tests.application.ctrl_start_fixture import prepared_launch
from tests.application.test_ctrl_setup_repair import Consent, TerminalOutput


def configuration(workspace: Path, body: str = '') -> Path:
    with open_ctrl_files(workspace, create=True):
        pass
    path = workspace / 'config.yaml'
    path.write_text('schema_version: 1\nstorage: {sqlite_path: data/inbox.db}\n' + body)
    return path


def test_repairs_parent_before_dispatch_when_run_uses_session_selection(tmp_path: Path) -> None:
    # Given a selected structural config, no DB parent, and traps on effectful preflight.
    config = configuration(tmp_path)
    errors = TerminalOutput()
    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
          patch('relay_engine.infrastructure.registry.Registry.discover',
                side_effect=AssertionError('discovery during preview')),
          patch('relay_engine.infrastructure.secrets.SecretResolver.get',
                side_effect=AssertionError('secret during preview')),
          patch('relay_engine.application.ctrl_commands.run_foreground', return_value=0) as run):
        # When the public controller prepares a forwarded run before starting its child.
        result = main(('--workspace', str(tmp_path), '-c', str(config), 'run'))
    # Then exactly one dispatch follows a completed private-directory repair.
    assert result == 0
    assert (tmp_path / 'data').stat().st_mode & 0o777 == 0o700
    assert not (tmp_path / 'data/inbox.db').exists()
    run.assert_called_once()
    assert json.loads(errors.getvalue().splitlines()[0])['diagnostic']['resource']['path'] == 'data'
    assert 'mkdir data: missing -> 0700' in errors.getvalue()


@pytest.mark.parametrize('change', ['replace', 'remove'])
def test_blocks_apply_when_configuration_changes_during_consent(
    tmp_path: Path, change: Literal['replace', 'remove'],
) -> None:
    # Given a preview captured from one config version and a user changing it before y.
    config = configuration(tmp_path)
    errors = TerminalOutput()

    def change_config() -> None:
        match change:
            case 'replace':
                config.write_text('schema_version: 1\nstorage: {sqlite_path: other/inbox.db}\n')
            case 'remove':
                config.unlink()
            case unreachable:
                assert_never(unreachable)

    with (patch('sys.stdin', Consent(change_config)), patch('sys.stderr', errors),
          patch('relay_engine.application.ctrl_commands.run_foreground') as run):
        # When consent returns after the structural selection has changed.
        result = main(('--workspace', str(tmp_path), 'run', '-c', str(config)))
    # Then the frozen plan is cancelled without applying or silently rebuilding it.
    assert result == 1
    run.assert_not_called()
    assert not (tmp_path / 'data').exists()
    assert not (tmp_path / 'other').exists()
    assert errors.getvalue().count('"repair_preview"') == 1
    receipt = json.loads(errors.getvalue().splitlines()[-1])
    match change:
        case 'replace':
            assert receipt['diagnostic']['code'] == 'record_binding_mismatch'
        case 'remove':
            assert receipt['diagnostic']['code'] == 'path_missing'
            assert receipt['diagnostic']['os_cause'] == 'not_found'
            assert receipt['diagnostic']['resource']['kind'] == 'config_file'
        case unreachable_change:
            assert_never(unreachable_change)


@pytest.mark.parametrize('command', [('matrix', 'login'),
                                    ('matrix', 'resume', '--client-id', '7')])
def test_repairs_only_matrix_root_when_onboarding_needs_local_prerequisites(
    tmp_path: Path, command: tuple[str, ...],
) -> None:
    # Given no registered Matrix identities, and independently missing DB and Matrix parents.
    config = configuration(tmp_path, 'matrix: {base_path: runtime/matrix}\n')
    errors = TerminalOutput()
    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
          patch('relay_engine.application.ctrl_commands.run_foreground', return_value=0) as run):
        # When login/resume reaches its local setup boundary before the main CLI.
        result = main(('--workspace', str(tmp_path), *command, '-c', str(config)))
    # Then only the Matrix root exists; no identity, crypto or inbox state is reconstructed.
    assert result == 0
    run.assert_called_once()
    root = tmp_path / 'runtime/matrix'
    assert root.stat().st_mode & 0o777 == 0o700
    assert tuple(root.iterdir()) == ()
    assert not (tmp_path / 'data').exists()


def test_refuses_root_creation_when_a_disabled_matrix_client_is_registered(tmp_path: Path) -> None:
    # Given structural registration, including a disabled identity whose root is lost.
    config = configuration(tmp_path, 'matrix: {}\nclients:\n'
                           '  - {id: "7", plugin: matrix_e2ee, enabled: false}\n')
    errors = TerminalOutput()
    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
          patch('relay_engine.application.ctrl_commands.run_foreground') as run):
        # When login would otherwise initialize a new Matrix root.
        result = main(('--workspace', str(tmp_path), 'matrix', 'login', '-c', str(config)))
    # Then executor admission refuses the lost identity scope before consent or dispatch.
    assert result == 1
    run.assert_not_called()
    assert not (tmp_path / 'runtime/matrix').exists()
    assert '"repair_preview"' not in errors.getvalue()
    assert 'runtime/matrix' in errors.getvalue()


@pytest.mark.parametrize('reference', ['../external', 'healthy-\u6d4b\u8bd5', 'healthy?private'])
def test_preserves_ordinary_dispatch_when_healthy_parent_is_outside_repair_display_policy(
    tmp_path: Path, reference: str,
) -> None:
    # Given a valid private parent using a path the repair display model cannot represent.
    workspace = tmp_path / 'workspace'
    workspace.mkdir(mode=0o700)
    parent = workspace / reference
    parent.mkdir(mode=0o700)
    config = configuration(workspace)
    config.write_text(json.dumps({'schema_version': 1,
                                 'storage': {'sqlite_path': reference + '/inbox.db'}}))
    errors = TerminalOutput()
    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
          patch('relay_engine.application.ctrl_commands.run_foreground', return_value=0) as run):
        # When the real command resolves this ordinary supported configuration.
        result = main(('--workspace', str(workspace), 'run', '-c', str(config)))
    # Then optional diagnostic repair adds no restriction or path disclosure.
    assert result == 0
    run.assert_called_once()
    assert errors.getvalue() == ''


def test_does_not_retry_effect_when_foreground_dispatch_raises_oserror(tmp_path: Path) -> None:
    # Given successful directory setup and an actual effect boundary fault.
    config = configuration(tmp_path)
    errors = TerminalOutput()
    failure = OSError(errno.EIO, 'effect fault')
    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
          patch('relay_engine.application.ctrl_commands.run_foreground',
                side_effect=failure) as run, pytest.raises(OSError) as raised):
        # When dispatch fails after consent, the exact error must propagate without repair retry.
        main(('--workspace', str(tmp_path), 'run', '-c', str(config)))
    # Then only the intended parent repair occurred and no second effect was attempted.
    assert raised.value is failure
    run.assert_called_once()
    assert (tmp_path / 'data').is_dir()
    assert errors.getvalue().count('"repair_preview"') == 1


def test_repairs_settings_during_acquisition_when_its_private_mode_is_wrong(tmp_path: Path) -> None:
    # Given a required settings record and an unrelated malformed state record.
    configuration(tmp_path)
    with open_ctrl_files(tmp_path) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        files.write(CtrlSettings(version=2, workspace=files.workspace), lock)
    root = tmp_path / 'runtime/notify_bot_ctrl'
    settings = root / 'settings.json'
    settings.chmod(0o644)
    (root / 'state.json').touch(mode=0o600)
    (root / 'state.json').write_text('{invalid CANARY')
    identity = settings.stat().st_ino
    errors = TerminalOutput()
    with patch('sys.stdin', Consent()), patch('sys.stderr', errors):
        # When settings show acquires exactly the metadata it requires.
        result = main(('--workspace', str(tmp_path), 'settings', 'show'))
    # Then mode repair preserves the file and does not validate unrelated state contents.
    assert result == 0
    assert settings.stat().st_ino == identity
    assert settings.stat().st_mode & 0o777 == 0o600
    assert 'chmod runtime/notify_bot_ctrl/settings.json: 0644 -> 0600' in errors.getvalue()
    assert 'CANARY' not in errors.getvalue()


@pytest.mark.parametrize('command', [('stop',), ('wait',), ('recover',)])
def test_ignores_current_yaml_when_lifecycle_observation_needs_no_configuration(
    tmp_path: Path, command: tuple[str, ...],
) -> None:
    # Given invalid selected YAML and otherwise empty established controller storage.
    config = configuration(tmp_path)
    config.write_text('{invalid CANARY')
    errors = TerminalOutput()
    with patch('sys.stderr', errors):
        # When a stop/wait/recover command uses durable lifecycle evidence.
        result = main(('--workspace', str(tmp_path), '-c', str(config), *command))
    # Then no structural config capture or configured directory repair is attempted.
    assert result == 0
    assert errors.getvalue() == ''
    assert not (tmp_path / 'data').exists()


def test_refuses_without_mutation_when_configured_directory_consent_is_noninteractive(
    tmp_path: Path,
) -> None:
    # Given piped input and a missing configured parent, despite an otherwise valid config.
    config = configuration(tmp_path)
    errors = TerminalOutput()
    with (patch('sys.stderr', errors),
          patch('relay_engine.application.ctrl_commands.run_foreground') as run):
        # When the one-shot command cannot collect terminal consent.
        result = main(('--workspace', str(tmp_path), 'run', '-c', str(config)))
    # Then it fails locally without a child, new directory or input wait.
    assert result == 1
    run.assert_not_called()
    assert not (tmp_path / 'data').exists()
    assert 'Apply this repair?' not in errors.getvalue()


@pytest.mark.parametrize('stage', ['apply', 'admission'])
def test_blocks_dispatch_when_configuration_changes_after_repair_apply(
    tmp_path: Path, stage: Literal['apply', 'admission'],
) -> None:
    # Given a config changed by a concurrent writer after the previewed mkdir succeeds.
    config = configuration(tmp_path)
    errors = TerminalOutput()
    original = os.fsync
    changed = False

    def sync(descriptor: int) -> None:
        nonlocal changed
        original(descriptor)
        if stage == 'apply' and not changed and (tmp_path / 'data').exists():
            changed = True
            config.write_text('schema_version: 1\nstorage: {sqlite_path: other/inbox.db}\n')

    @contextmanager
    def admission(files: CtrlFiles) -> Iterator[int]:
        with operation_reservation(files) as descriptor:
            if stage == 'admission':
                config.write_text('schema_version: 1\nstorage: {sqlite_path: other/inbox.db}\n')
            yield descriptor

    with (patch('sys.stdin', Consent()), patch('sys.stderr', errors), patch('os.fsync', sync),
          patch('relay_engine.application.ctrl_commands.operation_reservation', admission),
          patch('relay_engine.application.ctrl_commands.run_foreground') as run):
        # When cleanup completes but the original captured config no longer matches.
        result = main(('--workspace', str(tmp_path), 'run', '-c', str(config)))
    # Then the completed repair remains and changed configuration cannot reach dispatch.
    assert result == 1
    run.assert_not_called()
    assert (tmp_path / 'data').is_dir()
    assert not (tmp_path / 'other').exists()
    assert '"repair": "completed"' in errors.getvalue()
    assert '"repair_continuation": "failed"' in errors.getvalue()
    assert 'record_binding_mismatch' in errors.getvalue()


def test_retains_configuration_error_when_reload_setup_capture_fails(tmp_path: Path) -> None:
    # Given a typed safe configuration error before reload prerequisite probing.
    configuration(tmp_path)
    failure = ConfigurationError('yaml', 'invalid or unsafe YAML')
    with open_ctrl_files(tmp_path) as files:
        intent = prepared_launch(files)
        commands = ControllerCommands(files, CommandParsers(_legacy))
        command = find_command(('reload',))
        assert command is not None
        with (patch('relay_engine.application.ctrl_setup_config.capture_configuration',
                    side_effect=failure), pytest.raises(ConfigurationError) as raised):
            # When the public dispatcher prepares reload but has not entered its effects.
            commands.execute(command, ('reload', '-c', intent.config_path))
    # Then enrichment preserves the exact exception and safe reason with unobserved old state.
    assert raised.value is failure
    assert failure.reason == 'invalid or unsafe YAML'
    assert failure.diagnostic is not None
    assert failure.diagnostic.stage == 'reload_before_stop'
    assert failure.diagnostic.effects.stop_request_written is False
    assert failure.diagnostic.effects.replacement_started is False
    assert failure.diagnostic.effects.previous_stopped is None
