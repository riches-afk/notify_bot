import asyncio
import os
from pathlib import Path
from typing import Literal
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_reload import ManagedReload, ReloadRequest
from relay_engine.domain.ctrl_state import ControllerRecord, CtrlIntent, CtrlSettings, CtrlState
from relay_engine.domain.ctrl_values import EnvironmentCredentials, FileCredentials
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from tests.application.ctrl_reload_fixture import launches, matrix_candidate, running
from tests.application.ctrl_stop_fixture import FalsyCancellation


@pytest.mark.parametrize('mode', ['inherit', 'file', 'environment'])
def test_preflights_recorded_or_explicit_credentials_when_defaults_differ(
    tmp_path: Path, mode: Literal['inherit', 'file', 'environment'],
) -> None:
    # Given a real old launch, a local Matrix candidate and different selected defaults.
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, old):
        config, credentials = matrix_candidate(tmp_path)
        before = credentials.read_bytes(), dict(os.environ)
        intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
        assert intent is not None
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            files.write(intent.model_copy(update={'credentials': (
                FileCredentials(path=str(credentials)) if mode != 'file' else
                EnvironmentCredentials()
            )}), lock)
            files.write(CtrlSettings(
                version=1, workspace=files.workspace,
                selected_config=str(tmp_path / 'runtime/absent.yaml'),
                selected_credentials=str(tmp_path / 'runtime/absent.json'),
            ), lock)
        request = ReloadRequest(config, matrix_credentials=(
            'inherit' if mode == 'inherit' else credentials if mode == 'file' else None
        ))
        publish = CtrlFiles.write
        failure = FalsyCancellation()

        def interrupt(store: CtrlFiles, record: ControllerRecord, lock: CtrlLock) -> None:
            publish(store, record, lock)
            if isinstance(record, CtrlState) and record.operation == 'reload':
                raise failure

        # When preflight validates the real overlay but is interrupted before any stop request.
        with (patch.object(CtrlFiles, 'write', interrupt),
              patch('relay_engine.clients.matrix_e2ee.MatrixClient.__init__',
                    side_effect=AssertionError('provider client constructed')),
              patch('relay_engine.infrastructure.sqlite_connection._open_connection',
                    side_effect=AssertionError('engine storage opened')),
              pytest.raises(
                  ConfigurationError if mode == 'environment' else asyncio.CancelledError,
              )):
            asyncio.run(ManagedReload(files, processes).reload(request))
        # Then explicit environment mode cannot inherit, while both file modes passed local binding.
        assert (credentials.read_bytes(), dict(os.environ)) == before
        assert not (tmp_path / 'runtime/crypto').exists()
        assert launches(files) == {old.state.launch_id}
        with processes.open(old.state.launch_id) as handle:
            assert handle.wait(0) is None


def test_uses_environment_only_override_when_recorded_file_is_missing(tmp_path: Path) -> None:
    # Given a recorded credential reference is unavailable but the candidate needs no secrets.
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, old):
        intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
        assert intent is not None
        with files.lock() as lock:
            assert isinstance(lock, CtrlLock)
            files.write(intent.model_copy(update={
                'credentials': FileCredentials(path=str(tmp_path / 'runtime/missing.json')),
            }), lock)
        # When the operator explicitly selects environment-only for this replacement.
        result = asyncio.run(ManagedReload(files, processes).reload(ReloadRequest(
            matrix_credentials=None,
        )))
        # Then a real replacement becomes ready without consuming the missing recorded file.
        assert result.ready and result.state is not None
        new = files.read(CtrlIntent, launch_id=result.state.launch_id)
        assert new is not None and new.credentials == EnvironmentCredentials()
