import json
import os
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.cli_ctrl import main
from tests.application.test_ctrl_setup_config import configuration
from tests.application.test_ctrl_setup_repair import Consent, TerminalOutput


@pytest.mark.parametrize('command', ['run', 'start'])
@pytest.mark.parametrize('root_state', ['missing', 'healthy', 'omitted'])
def test_prepares_matrix_root_when_engine_has_no_registered_clients(
    tmp_path: Path, command: Literal['run', 'start'],
    root_state: Literal['missing', 'healthy', 'omitted'],
) -> None:
    # Given healthy DB storage and a missing, healthy or unconfigured Matrix root.
    match root_state:
        case 'missing' | 'healthy':
            body = 'matrix: {}\n'
        case 'omitted':
            body = ''
        case unreachable_body:
            assert_never(unreachable_body)
    config = configuration(tmp_path, body)
    (tmp_path / 'data').mkdir(mode=0o700)
    root = tmp_path / 'runtime/matrix'
    match root_state:
        case 'healthy':
            root.mkdir(mode=0o700)
            identity: int | None = root.stat().st_ino
        case 'missing' | 'omitted':
            identity = None
        case unreachable_root:
            assert_never(unreachable_root)
    errors = TerminalOutput()

    def inspect_prompt() -> None:
        assert root_state == 'missing'
        assert not root.exists()
        lines = errors.getvalue().splitlines()
        assert json.loads(lines[0])['diagnostic']['code'] == 'path_missing'
        preview = json.loads(lines[1])['repair_preview']
        assert preview['actions'] == [
            {'operation': 'mkdir', 'path': 'runtime/matrix', 'before': None, 'mode': 0o700},
        ]

    reached = LookupError()
    with (patch('sys.stdin', Consent(inspect_prompt)), patch('sys.stderr', errors),
          patch('relay_engine.application.ctrl_commands.run_foreground',
                side_effect=reached) as run,
          patch('relay_engine.application.ctrl_start.ManagedStart.start',
                side_effect=reached) as start,
          pytest.raises(LookupError) as raised):
        # When exact-y consent, if required, precedes the original run/start dispatch.
        main(('--workspace', str(tmp_path), command, '-c', str(config)))
    # Then dispatch occurs once after authorized creation or without unsolicited repair.
    assert raised.value is reached
    match command:
        case 'run':
            run.assert_called_once()
            start.assert_not_called()
        case 'start':
            start.assert_called_once()
            run.assert_not_called()
        case unreachable_command:
            assert_never(unreachable_command)
    match root_state:
        case 'missing':
            assert errors.getvalue().count('Apply this repair? [y/N]: ') == 1
            assert json.loads(errors.getvalue().splitlines()[-1])['repair'] == 'completed'
            assert root.stat().st_mode & 0o777 == 0o700
            assert root.stat().st_uid == os.geteuid()
            assert tuple(root.iterdir()) == ()
        case 'healthy':
            assert errors.getvalue() == ''
            assert root.stat().st_ino == identity
            assert tuple(root.iterdir()) == ()
        case 'omitted':
            assert errors.getvalue() == ''
            assert not root.exists()
        case unreachable_result:
            assert_never(unreachable_result)
