from pathlib import Path
from typing import Literal, assert_never

import pytest

from relay_engine.domain.ctrl_repair import DatabaseDirectory, RepairRequest
from relay_engine.domain.ctrl_state import CtrlIntent, CtrlSettings, CtrlState
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.runtime_status import FileIdentity
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_history import CtrlHistory
from relay_engine.infrastructure.ctrl_prompt_history import PromptHistory
from relay_engine.infrastructure.ctrl_repair import inspect_repair


@pytest.mark.parametrize('line', ['settings show', 'start'])
def test_prepares_missing_database_parent_when_only_command_recall_exists(
    tmp_path: Path, line: str,
) -> None:
    # Given ordinary prompt recall and settings, without any durable launch or DB binding.
    with open_ctrl_files(tmp_path, create=True) as files:
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            files.write(CtrlSettings(version=2, workspace=files.workspace), lock)
        PromptHistory(CtrlHistory(files)).append_string(line)
    root = tmp_path / 'runtime/notify_bot_ctrl'
    history = (root / 'history.jsonl').read_bytes()
    identities = {name: (root / name).stat().st_ino
                  for name in ('controller.lock', 'history.lock', 'settings.json', 'history.jsonl')}
    request = RepairRequest(database=DatabaseDirectory(path='data'))
    # When accepting the missing first-use database parent repair.
    with inspect_repair(tmp_path, request) as plan:
        actions = tuple((action.operation, action.path) for action in plan.preview.actions)
        result = plan.apply()
    # Then only the DB parent is created and existing controller evidence is preserved.
    assert result.diagnostic is None
    assert actions == (('mkdir', 'data'),)
    assert list((tmp_path / 'data').iterdir()) == []
    assert (tmp_path / 'data').stat().st_mode & 0o777 == 0o700
    assert (root / 'history.jsonl').read_bytes() == history
    assert {name: (root / name).stat().st_ino for name in identities} == identities


@pytest.mark.parametrize('evidence', ['state', 'launch', 'intent'])
def test_refuses_missing_database_parent_when_durable_launch_evidence_exists(
    tmp_path: Path, evidence: Literal['state', 'launch', 'intent'],
) -> None:
    # Given recall alongside prior state, a launch reservation or a persisted DB intent.
    with open_ctrl_files(tmp_path, create=True) as files:
        PromptHistory(CtrlHistory(files)).append_string('settings show')
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            match evidence:
                case 'state':
                    files.write(CtrlState(
                        version=2, workspace=files.workspace, launch_id='prior',
                        operation_id='prior-start', operation='start', phase='exited',
                        updated_at_ms=0,
                    ), lock)
                case 'launch':
                    files.create_launch('prior', lock)
                case 'intent':
                    files.create_launch('prior', lock)
                    files.write(CtrlIntent(
                        version=2, workspace=files.workspace, launch_id='prior',
                        operation_id='prior-start', mode='detached', cwd=str(tmp_path),
                        interpreter=str(tmp_path / 'python'),
                        interpreter_identity=FileIdentity(1, 2),
                        config_path=str(tmp_path / 'config.yaml'), config_digest='0' * 64,
                        database_path=str(tmp_path / 'data/inbox.db'),
                        database_parent=FileIdentity(1, 3), database_identity=None,
                        boot_id='prior-boot', created_at_ms=0,
                    ), lock)
                case unreachable:
                    assert_never(unreachable)
    request = RepairRequest(database=DatabaseDirectory(path='data'))
    # When inspecting; Then recall cannot hide durable evidence or authorize reconstruction.
    with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path, request):
        pytest.fail('lost database parent reconstructed')
    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.code, raised.value.diagnostic.resource.path) == (
        'path_missing', 'data')
    assert not (tmp_path / 'data').exists()


@pytest.mark.parametrize('entry', ['controller.lock', 'history.lock', 'launches'])
def test_refuses_reconstruction_when_recall_root_has_lost_required_entry(
    tmp_path: Path, entry: str,
) -> None:
    # Given command recall without durable launches, but a missing stable controller entry.
    with open_ctrl_files(tmp_path, create=True) as files:
        PromptHistory(CtrlHistory(files)).append_string('settings show')
    root = tmp_path / 'runtime/notify_bot_ctrl'
    history = (root / 'history.jsonl').read_bytes()
    target = root / entry
    if target.is_dir():
        target.rmdir()
    else:
        target.unlink()
    request = RepairRequest(database=DatabaseDirectory(path='data'))
    # When inspecting; Then an ordinary recall root is never treated as empty first use.
    with pytest.raises(CtrlError) as raised, inspect_repair(tmp_path, request):
        pytest.fail('lost controller entry reconstructed')
    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.code, raised.value.diagnostic.resource.path) == (
        'path_missing', f'runtime/notify_bot_ctrl/{entry}')
    assert (root / 'history.jsonl').read_bytes() == history
    assert not (tmp_path / 'data').exists()
