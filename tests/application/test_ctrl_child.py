import asyncio
import signal
from dataclasses import replace
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_child import ManagedChild, prepare_child
from relay_engine.application.runtime import Runtime
from relay_engine.bootstrap import run
from relay_engine.domain.ctrl_state import CtrlChild, CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from tests.application.ctrl_start_fixture import prepared_launch


@pytest.mark.parametrize('phase', ['before', 'after'])
def test_latches_stop_before_runtime_when_request_precedes_or_follows_registration(
    tmp_path: Path, phase: str,
) -> None:
    # Given a real durable request either before or immediately after the registration write.
    previous = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)

        def request_stop() -> None:
            with files.lock() as controller:
                assert isinstance(controller, CtrlLock)
                original(files, CtrlStopRequest(
                    version=2, workspace=files.workspace, launch_id=intent.launch_id,
                    operation_id='stop-1', requested_at_ms=1,
                ), controller)

        original = CtrlFiles.write

        def write(store: CtrlFiles, record: CtrlChild, lock: CtrlLock) -> None:
            original(store, record, lock)
            if record.status == 'registered':
                request_stop()

        if phase == 'before':
            request_stop()
        with files.lock('reservation', launch_id=intent.launch_id) as reservation:
            assert isinstance(reservation, CtrlLock)
            child = ManagedChild(files, intent, reservation)
            try:
                # When bootstrap registers, the request must be consumed before parsing/config I/O.
                with (patch('relay_engine.application.runtime.capture_configuration',
                            side_effect=AssertionError('Runtime work before stop latch')),
                      patch.object(CtrlFiles, 'write', write if phase == 'after' else original)):
                    run(Path(intent.config_path), managed=child.hooks)
                # Then registration exists but no engine database or sidecar has been created.
                registered = files.read(CtrlChild, launch_id=intent.launch_id)
                assert registered is not None and registered.status == 'registered'
                assert not Path(intent.database_path).exists()
                assert not Path(intent.database_path).with_name('.inbox.db.runtime').exists()
            finally:
                signal.signal(signal.SIGINT, previous[0])
                signal.signal(signal.SIGTERM, previous[1])


def test_registration_failure_prevents_engine_when_atomic_publish_fails(tmp_path: Path) -> None:
    # Given the actual registration writer fails at its atomic replace boundary.
    previous = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        with files.lock('reservation', launch_id=intent.launch_id) as reservation:
            assert isinstance(reservation, CtrlLock)
            child = ManagedChild(files, intent, reservation)
            try:
                # When bootstrap invokes the real registration hook, Runtime must not enter.
                with (patch('relay_engine.infrastructure.ctrl_records.os.replace',
                            side_effect=OSError('private-error-canary')),
                      patch('relay_engine.application.runtime.capture_configuration',
                            side_effect=AssertionError('unregistered Runtime')),
                      pytest.raises(CtrlError) as raised):
                    run(Path(intent.config_path), managed=child.hooks)
                # Then only a safe publication error survives, with no engine resources.
                assert raised.value.category == 'publication'
                assert files.read(CtrlChild, launch_id=intent.launch_id) is None
                assert not Path(intent.database_path).exists()
            finally:
                signal.signal(signal.SIGINT, previous[0])
                signal.signal(signal.SIGTERM, previous[1])


@pytest.mark.parametrize('damage', ['yaml', 'parent', 'database'])
def test_rejects_changed_binding_before_owner_when_preparation_is_stale(
    tmp_path: Path, damage: str,
) -> None:
    # Given a completed preparation, then replacement of one pinned input.
    with open_ctrl_files(tmp_path, create=True) as files:
        parent = tmp_path / 'runtime/data'
        parent.mkdir(mode=0o700)
        database = parent / 'inbox.db'
        if damage == 'database':
            database.write_bytes(b'old database')
        intent = prepared_launch(files, database=database)
        if damage == 'database':
            replacement = database.with_name('replacement.db')
            replacement.write_bytes(b'new database')
            replacement.replace(database)
        elif damage == 'parent':
            parent.rename(parent.with_name('retired-data'))
            parent.mkdir(mode=0o700)
        else:
            config = Path(intent.config_path)
            config.write_text(config.read_text() + '# changed input\n')
        with files.lock('reservation', launch_id=intent.launch_id) as reservation:
            assert isinstance(reservation, CtrlLock)
            child = ManagedChild(files, intent, reservation)
            # When Runtime reaches its boundary, no owner or SQLite opener may be entered.
            with (patch('relay_engine.infrastructure.runtime_sidecar.open_runtime_owner',
                        side_effect=AssertionError('owner entered before binding guard')),
                  pytest.raises(CtrlError) as raised):
                asyncio.run(Runtime(Path(intent.config_path), managed=child.hooks).run())
            # Then the stale input is rejected before any persistent engine state.
            assert raised.value.category == 'binding'
            assert not database.with_name('.inbox.db.runtime').exists()


@pytest.mark.parametrize('damage', ['interpreter', 'boot', 'cwd', 'digest'])
def test_rejects_launch_when_closed_child_provenance_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    damage: Literal['interpreter', 'boot', 'cwd', 'digest'],
) -> None:
    # Given a reserved launch whose closed-entrypoint binding was altered.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        match damage:
            case 'interpreter':
                altered = intent.model_copy(update={
                    'interpreter_identity': replace(intent.interpreter_identity, inode=0),
                })
            case 'boot':
                altered = intent.model_copy(update={'boot_id': 'different-boot'})
            case 'digest':
                altered = intent.model_copy(update={'config_digest': '0' * 64})
            case 'cwd':
                altered = intent
            case unreachable:
                assert_never(unreachable)
        with files.lock() as controller:
            assert isinstance(controller, CtrlLock)
            files.write(altered, controller)
        if damage != 'cwd':
            monkeypatch.chdir(tmp_path)
        # When the real child preparation validates its inherited descriptor and launch.
        with (files.lock('reservation', launch_id=intent.launch_id) as reservation,
              pytest.raises(CtrlError) as raised):
            assert isinstance(reservation, CtrlLock)
            prepare_child(tmp_path, intent.launch_id, reservation.descriptor)
        # Then no registration can be published for the foreign launch context.
        assert raised.value.category == 'binding'
        assert files.read(CtrlChild, launch_id=intent.launch_id) is None
