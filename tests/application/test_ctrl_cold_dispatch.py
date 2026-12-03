import json
import subprocess
import sys
from pathlib import Path
from stat import S_IMODE
from typing import Literal, assert_never

import pytest

from relay_engine.domain.ctrl_state import CtrlSettings
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_foreground import operation_reservation
from tests.application.ctrl_console_fixture import environment, invoke


def direct(workspace: Path, words: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        (sys.executable, '-m', 'relay_engine', *words), cwd=workspace, env=environment(),
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=20,
    )


def snapshot(workspace: Path) -> tuple[tuple[str, int, int, bytes], ...]:
    entries = []
    for path in sorted(workspace.rglob('*')):
        info = path.lstat()
        content = (str(path.readlink()).encode() if path.is_symlink() else
                   path.read_bytes() if path.is_file() else b'')
        entries.append((str(path.relative_to(workspace)), info.st_ino,
                        S_IMODE(info.st_mode), content))
    return tuple(entries)


def damage_controller(workspace: Path, damage: Literal['record', 'lock', 'directory']) -> None:
    with open_ctrl_files(workspace, create=True):
        pass
    root = workspace / 'runtime/notify_bot_ctrl'
    match damage:
        case 'record':
            (root / 'settings.json').touch(mode=0o600)
            (root / 'settings.json').write_bytes(b'{invalid CANARY')
        case 'lock':
            (root / 'controller.lock').unlink()
        case 'directory':
            root.chmod(0o755)
        case unreachable:
            assert_never(unreachable)


@pytest.mark.parametrize('scenario', [
    (('status',), 1), (('health',), 1), (('queue', 'list'), 1),
    (('dlq', 'list'), 1), (('dlq', 'show', '--', '--help'), 1),
    (('config', 'check'), 0), (('matrix', 'lsid'), 0),
])
@pytest.mark.parametrize('session', [False, True])
def test_preserves_direct_contract_without_mutation_when_cold_config_is_explicit(
    tmp_path: Path, scenario: tuple[tuple[str, ...], int], session: bool,
) -> None:
    # Given local configuration, no controller, and no database parent.
    words, expected = scenario
    config = tmp_path / 'selected "literal" ;$.yaml'
    config.write_text('schema_version: 1\nstorage: {sqlite_path: data/inbox.db}\n')
    flags = ('-c', config.name)
    before = snapshot(tmp_path)
    legacy = direct(tmp_path, (*words[:-2], *flags, *words[-2:])
                    if '--' in words else (*words, *flags))
    arguments = (*flags, *words) if session else (
        (*words[:-2], *flags, *words[-2:]) if '--' in words else (*words, *flags)
    )

    # When the real controller forwards the selected cold command.
    result = invoke(tmp_path, *arguments)

    # Then forwarding preserves both streams and exit status without creating local state.
    assert legacy.returncode == expected, legacy.stderr
    assert (result.returncode, result.stdout, result.stderr) == (
        legacy.returncode, legacy.stdout, legacy.stderr)
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize('selection', ['stored', 'session', 'command'])
def test_preserves_selection_without_admission_when_controller_defaults_exist(
    tmp_path: Path, selection: Literal['stored', 'session', 'command'],
) -> None:
    # Given distinct structural results and an existing selected configuration.
    for client in ('1', '2', '3'):
        (tmp_path / f'{client}.yaml').write_text(
            'schema_version: 1\nmatrix: {}\nclients:\n'
            f'  - {{id: "{client}", plugin: matrix_e2ee, enabled: false}}\n')
    arguments: tuple[str, ...]
    match selection:
        case 'stored':
            arguments, selected = ('matrix', 'lsid'), '1.yaml'
        case 'session':
            arguments, selected = ('-c', '2.yaml', 'matrix', 'lsid'), '2.yaml'
        case 'command':
            arguments = ('-c', '2.yaml', 'matrix', 'lsid', '--config=3.yaml')
            selected = '3.yaml'
        case unreachable:
            assert_never(unreachable)
    with open_ctrl_files(tmp_path, create=True) as files, files.lock() as lock:
        assert isinstance(lock, CtrlLock)
        files.write(CtrlSettings(version=2, workspace=files.workspace,
                                 selected_config=str(tmp_path / '1.yaml')), lock)
        with operation_reservation(files):
            before = snapshot(tmp_path)
            legacy = direct(tmp_path, ('matrix', 'lsid', '-c', selected))

            # When controller and foreground admission are both held by another invocation.
            result = invoke(tmp_path, *arguments)

            # Then the real handler resolves the right config without writing or taking admission.
            assert legacy.returncode == 0, legacy.stderr
            assert (result.returncode, result.stdout, result.stderr) == (
                legacy.returncode, legacy.stdout, legacy.stderr)
            assert snapshot(tmp_path) == before


@pytest.mark.parametrize('damage', ['record', 'lock', 'directory'])
@pytest.mark.parametrize('session', [False, True])
def test_bypasses_unrelated_defaults_when_explicit_config_and_controller_damage_coexist(
    tmp_path: Path, damage: Literal['record', 'lock', 'directory'], session: bool,
) -> None:
    # Given an unusable controller default and independent valid configuration.
    config = tmp_path / 'selected.yaml'
    config.write_text('schema_version: 1\n')
    damage_controller(tmp_path, damage)
    before = snapshot(tmp_path)
    words = ('matrix', 'lsid')
    flags = ('-c', config.name)
    legacy = direct(tmp_path, (*words, *flags))

    # When either an explicit command or session config avoids stored defaults.
    result = invoke(tmp_path, *flags, *words) if session else invoke(tmp_path, *words, *flags)

    # Then unrelated controller damage cannot hide the selected handler's output.
    assert legacy.returncode == 0, legacy.stderr
    assert (result.returncode, result.stdout, result.stderr) == (
        legacy.returncode, legacy.stdout, legacy.stderr)
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize('words', [('status',), ('config', 'check'), ('matrix', 'lsid')])
def test_returns_usage_without_mutation_when_config_and_controller_are_absent(
    tmp_path: Path, words: tuple[str, ...],
) -> None:
    # Given no saved or session configuration and no infrastructure.
    # When a cold command needs configuration.
    result = invoke(tmp_path, *words)
    # Then absence remains usage failure without initializing settings or storage.
    assert result.returncode == 2, result.stderr
    assert result.stdout == ''
    assert snapshot(tmp_path) == ()


@pytest.mark.parametrize('damage,code', [
    ('record', 'record_invalid_json'), ('lock', 'path_missing'),
    ('directory', 'path_mode_mismatch'),
])
def test_preserves_default_failure_without_mutation_when_existing_controller_is_unsafe(
    tmp_path: Path, damage: Literal['record', 'lock', 'directory'], code: str,
) -> None:
    # Given unsafe existing controller evidence without an explicit config override.
    damage_controller(tmp_path, damage)
    before = snapshot(tmp_path)

    # When resolving the controller's stored selection.
    result = invoke(tmp_path, 'matrix', 'lsid')

    # Then unsafe state is reported rather than treated as missing or repaired.
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stderr)['diagnostic']['code'] == code
    assert 'CANARY' not in result.stdout + result.stderr
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize('words', [
    ('status', '--unknown', 'CANARY'), ('queue', 'list', '--limit', '0'),
    ('dlq', 'show'), ('config', 'check', '--yes'),
    ('matrix', 'lsid', '--client-id', '1'),
])
def test_rejects_syntax_without_mutation_when_cold_defaults_are_unusable(
    tmp_path: Path, words: tuple[str, ...],
) -> None:
    # Given unrelated malformed controller defaults and invalid cold command syntax.
    root = tmp_path / 'runtime/notify_bot_ctrl'
    root.mkdir(parents=True, mode=0o700)
    (root / 'settings.json').write_bytes(b'{invalid CANARY')
    before = snapshot(tmp_path)

    # When parsing through the real controller entrypoint.
    result = invoke(tmp_path, *words)

    # Then syntax wins without opening or creating controller admission state.
    assert result.returncode == 2, result.stderr
    assert result.stdout == ''
    assert 'CANARY' not in result.stderr
    assert snapshot(tmp_path) == before
