from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import anyio
import pytest

from relay_engine.application.ctrl_readiness import read_start_readiness
from relay_engine.domain.inbox import StorageError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.application.ctrl_stop_fixture import ready_gate


def test_propagates_storage_when_registered_readiness_database_probe_fails(tmp_path: Path) -> None:
    import sqlite3

    # Given real published readiness whose independent database probe is now broken.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        with closing(sqlite3.connect(tmp_path / 'runtime/inbox.db')) as connection:
            connection.execute('DROP TABLE delivery_attempts')
        # When the compatibility readiness surface reads the real database.
        with pytest.raises(StorageError) as raised:
            anyio.run(read_start_readiness, files, CtrlProcesses(files),
                      gate.result.state.launch_id)
        # Then storage failure is fatal rather than an ordinary pending observation.
        assert raised.value.category == 'database'


@pytest.mark.parametrize('failure', [StorageError('io'), RuntimeError('private sentinel')])
def test_preserves_fault_identity_when_readiness_probe_raises(
    tmp_path: Path, failure: StorageError | RuntimeError,
) -> None:
    # Given real ready metadata and a fault at the narrow database probe boundary.
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate:
        with (patch('relay_engine.infrastructure.sqlite_operations._SqliteOperationsReader.probe',
                    side_effect=failure), pytest.raises(type(failure)) as raised):
            # When readiness observes storage; Then the original fault crosses unchanged.
            anyio.run(read_start_readiness, files, CtrlProcesses(files),
                      gate.result.state.launch_id)
        assert raised.value is failure
