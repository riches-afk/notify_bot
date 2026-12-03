import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import product
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_setup import RepairPreparation, _repair
from relay_engine.application.ctrl_setup_config import (
    SetupContinuation,
    SetupKind,
    setup_configuration,
)
from relay_engine.cli_ctrl import main
from relay_engine.domain.ctrl_repair import RepairRequest, RepairResult
from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, open_ctrl_files
from relay_engine.infrastructure.ctrl_foreground import operation_reservation
from relay_engine.infrastructure.ctrl_repair_pins import Pins
from tests.application.ctrl_start_fixture import prepared_launch
from tests.application.test_ctrl_setup_config import configuration
from tests.application.test_ctrl_setup_repair import Consent, TerminalOutput

type Scenario = tuple[
    Literal['start', 'run', 'reload'],
    Literal['data', 'runtime/matrix'],
    Literal['after_repair', 'admission', 'repair_return', 'cleanup'],
]


@pytest.mark.parametrize('scenario', tuple(product(
    ('start', 'run', 'reload'), ('data', 'runtime/matrix'),
    ('after_repair', 'admission', 'repair_return', 'cleanup'),
)))
def test_blocks_dispatch_when_approved_prerequisite_is_replaced(
    tmp_path: Path, scenario: Scenario,
) -> None:
    # Given real configured directories, with exactly one prerequisite needing approved repair.
    command, target, stage = scenario
    config = configuration(tmp_path, 'matrix: {base_path: runtime/matrix}\n')
    database = tmp_path / 'data'
    root = tmp_path / 'runtime/matrix'
    directory = tmp_path / target
    match target:
        case 'data':
            root.mkdir(mode=0o700)
        case 'runtime/matrix':
            database.mkdir(mode=0o700)
        case unreachable_target:
            assert_never(unreachable_target)
    with open_ctrl_files(tmp_path) as files:
        match command:
            case 'reload':
                if not database.exists():
                    database.mkdir(mode=0o700)
                prepared_launch(files, database=database / 'inbox.db')
                if directory.exists():
                    directory.chmod(0o755)
            case 'start' | 'run':
                pass
            case unreachable_command:
                assert_never(unreachable_command)
        state = files.read(CtrlState)
        launches = tmp_path / 'runtime/notify_bot_ctrl/launches'
        original_launches = tuple(launches.iterdir())
        errors = TerminalOutput()
        close_pins = Pins.close

        def swap() -> None:
            assert directory.stat().st_mode & 0o777 == 0o700
            directory.rename(directory.with_name('approved-original'))
            directory.mkdir(mode=0o700)

        def repair(
            workspace: Path, request: RepairRequest | None = None,
            preparation: RepairPreparation | None = None,
        ) -> RepairResult | None:
            result = _repair(workspace, request, preparation)
            assert result is not None
            match stage:
                case 'repair_return':
                    swap()
                case 'after_repair' | 'admission' | 'cleanup':
                    pass
                case unreachable_repair:
                    assert_never(unreachable_repair)
            return result

        def cleanup(pins: Pins) -> CtrlError | None:
            match stage:
                case 'cleanup':
                    pin = pins.nodes[target]
                    original = os.fstat(pin.descriptor)
                    assert os.path.samestat(original, directory.stat())
                    swap()
                    assert os.path.samestat(original, os.fstat(pin.descriptor))
                case 'after_repair' | 'admission' | 'repair_return':
                    pass
                case unreachable_cleanup:
                    assert_never(unreachable_cleanup)
            return close_pins(pins)

        def setup(store: CtrlFiles, path: Path | None, kind: SetupKind) -> SetupContinuation | None:
            continuation = setup_configuration(store, path, kind)
            assert '"repair": "completed"' in errors.getvalue()
            match stage:
                case 'after_repair':
                    swap()
                case 'admission' | 'repair_return' | 'cleanup':
                    pass
                case unreachable_stage:
                    assert_never(unreachable_stage)
            return continuation

        @contextmanager
        def admission(store: CtrlFiles) -> Iterator[int]:
            with operation_reservation(store) as descriptor:
                match stage:
                    case 'admission':
                        swap()
                    case 'after_repair' | 'repair_return' | 'cleanup':
                        pass
                    case unreachable_stage:
                        assert_never(unreachable_stage)
                yield descriptor

        with (patch('sys.stdin', Consent()), patch('sys.stderr', errors),
              patch('relay_engine.application.ctrl_setup_config._repair', repair),
              patch.object(Pins, 'close', cleanup),
              patch('relay_engine.application.ctrl_commands.setup_configuration', setup),
              patch('relay_engine.application.ctrl_commands.operation_reservation', admission),
              patch('relay_engine.application.ctrl_command_lifecycle.operation_reservation',
                    admission),
              patch('relay_engine.application.ctrl_commands.run_foreground',
                    side_effect=AssertionError('run dispatched replaced prerequisite')) as run,
              patch('relay_engine.application.ctrl_start.ManagedStart.start',
                    side_effect=AssertionError('start dispatched replaced prerequisite')) as start,
              patch('relay_engine.application.ctrl_command_lifecycle.ManagedReload.reload',
                    side_effect=AssertionError('reload dispatched replacement')) as reload):
            # When the public command encounters a replacement during or after repair cleanup.
            result = main(('--workspace', str(tmp_path), command, '-c', str(config)))
        # Then admission rejects the replacement with no fresh plan, effect, or lifecycle marker.
        assert result == 1
        run.assert_not_called()
        start.assert_not_called()
        reload.assert_not_called()
        assert files.read(CtrlState) == state
        assert tuple(launches.iterdir()) == original_launches
        assert not tuple(launches.glob('*/stop-request.json'))
        assert tuple(directory.iterdir()) == ()
        assert errors.getvalue().count('"repair_preview"') == 1
        reports = [json.loads(line) for line in errors.getvalue().splitlines()
                   if line.startswith('{')]
        repair_receipt = next(report for report in reports if 'repair' in report)
        assert set(repair_receipt) == {'repair', 'consent', 'completed'}
        receipt = json.loads(errors.getvalue().splitlines()[-1])
        assert receipt['repair_continuation'] == 'failed'
        diagnostic = receipt['diagnostic']
        assert diagnostic['code'] == 'path_changed'
        assert diagnostic['resource']['path'] == target
        assert 'os_cause' not in diagnostic
        match command:
            case 'reload':
                assert diagnostic['stage'] == 'reload_before_stop'
                assert diagnostic['effects']['stop_request_written'] is False
                assert diagnostic['effects']['replacement_started'] is False
            case 'start' | 'run':
                pass
            case unreachable_result:
                assert_never(unreachable_result)
