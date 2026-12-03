import asyncio
import signal
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine import bootstrap
from relay_engine.application.ctrl_start import ManagedStart, StartRequest
from relay_engine.application.runtime import Runtime
from relay_engine.application.runtime_hooks import ManagedRuntimeHooks
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.domain.database_binding import DatabaseBinding
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.matrix_storage import MatrixStorageLayout
from relay_engine.domain.runtime_status import FileIdentity, RuntimeSnapshot
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from relay_engine.infrastructure.database_binding import inspect_database_binding
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.runtime_files import OwnerFiles
from tests.application.ctrl_gated_fixture import gated_start
from tests.application.ctrl_start_fixture import minimal_config


async def unexpected_running(snapshot: RuntimeSnapshot) -> None:
    raise AssertionError('pre-stopped runtime published running')


def test_aborts_before_configuration_when_registration_fails(tmp_path: Path) -> None:
    # Given handlers must already be graceful, but registration persistence fails.
    previous = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    failure = CtrlError('publication')

    def register() -> bool:
        assert callable(signal.getsignal(signal.SIGINT))
        assert callable(signal.getsignal(signal.SIGTERM))
        raise failure

    hooks = ManagedRuntimeHooks(
        DatabaseBinding(tmp_path / 'inbox.db', FileIdentity(1, 2), None),
        register, lambda: None, unexpected_running,
    )
    try:
        # When registration fails, the original failure must escape without Runtime work.
        with (patch('relay_engine.application.runtime.capture_configuration',
                    side_effect=AssertionError('configuration read')),
              pytest.raises(CtrlError) as raised):
            bootstrap.run(tmp_path / 'missing.yaml', managed=hooks)
        # Then managed handlers survive the failed invocation and repeated late stops.
        assert raised.value is failure
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(signal.SIGTERM, None)
        handler(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGINT, previous[0])
        signal.signal(signal.SIGTERM, previous[1])


def test_skips_configuration_when_registration_consumes_durable_stop(tmp_path: Path) -> None:
    # Given a stop request is consumed by registration, before the event loop exists.
    previous = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    hooks = ManagedRuntimeHooks(
        DatabaseBinding(tmp_path / 'inbox.db', FileIdentity(1, 2), None),
        lambda: True, lambda: None, unexpected_running,
    )
    try:
        # When bootstrap starts, no configuration or database is required.
        bootstrap.run(tmp_path / 'missing.yaml', managed=hooks)
        # Then the retained handler remains harmless after asyncio.run has closed its loop.
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(signal.SIGTERM, None)
        handler(signal.SIGTERM, None)
        assert not (tmp_path / 'inbox.db').exists()
    finally:
        signal.signal(signal.SIGINT, previous[0])
        signal.signal(signal.SIGTERM, previous[1])


def test_restores_handlers_when_legacy_invocation_returns(tmp_path: Path) -> None:
    # Given the original bootstrap API and an already latched stop.
    previous = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    runtime = Runtime(tmp_path / 'missing.yaml')
    runtime.stop()
    # When the ordinary foreground invocation finishes.
    with patch('relay_engine.bootstrap.Runtime', return_value=runtime):
        bootstrap.run(tmp_path / 'missing.yaml')
    # Then its prior signal dispositions are restored exactly.
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == previous


def test_rejects_database_before_owner_when_managed_binding_differs(tmp_path: Path) -> None:
    # Given a valid config redirected away from the pinned database.
    path = tmp_path / 'config.yaml'
    database = tmp_path / 'redirected.db'
    path.write_text(f'schema_version: 1\nstorage: {{sqlite_path: {database}}}\n')
    hooks = ManagedRuntimeHooks(
        inspect_database_binding(tmp_path / 'intended.db'),
        lambda: False, lambda: None, unexpected_running,
    )
    # When Runtime reaches the ownership boundary.
    with pytest.raises(CtrlError) as raised:
        asyncio.run(Runtime(path, managed=hooks).run())
    # Then neither the redirected database nor its sidecar has been created.
    assert raised.value.category == 'binding'
    assert set(tmp_path.iterdir()) == {path}


def test_preserves_binding_error_when_owned_managed_recheck_fails(tmp_path: Path) -> None:
    # Given
    matrix = tmp_path / 'matrix'
    matrix.mkdir(mode=0o700)
    database = tmp_path / 'inbox.db'
    path = tmp_path / 'relay.yaml'
    path.write_text(f'schema_version: 1\nstorage: {{sqlite_path: {database}}}\n'
                    f'matrix: {{base_path: {matrix}}}\n', encoding='utf-8')
    failure = CtrlError('binding')
    checks = 0

    def verify() -> None:
        nonlocal checks
        checks += 1
        if checks == 2:
            with (pytest.raises(MatrixStorageError),
                  open_matrix_root(MatrixStorageLayout(matrix), exclusive=True)):
                raise AssertionError('managed recheck preceded root ownership')
            contender = OwnerFiles(database)
            try:
                with pytest.raises(BlockingIOError):
                    contender.acquire()
            finally:
                contender.close()
            raise failure

    hooks = ManagedRuntimeHooks(inspect_database_binding(database), lambda: False,
                                verify, unexpected_running)
    # When / Then
    with (patch.object(Registry, 'discover', side_effect=AssertionError('early preflight')),
          pytest.raises(CtrlError) as raised):
        asyncio.run(Runtime(path, managed=hooks).run())
    assert raised.value is failure
    assert not database.exists()


def test_retains_reservation_and_handlers_when_interpreter_finalizer_is_blocked(
    tmp_path: Path,
) -> None:
    # Given the production Runtime entrypoint and a controlled real atexit finalizer.
    with open_ctrl_files(tmp_path, create=True) as files:
        request = StartRequest(minimal_config(tmp_path), wait_seconds=0.01)
        with gated_start(files, request) as gate:
            gate.channel.sendall(b'R')
            ready = asyncio.run(ManagedStart(files).start(
                StartRequest(request.config_path, wait_seconds=15),
            ))
            assert ready.ready
            with CtrlProcesses(files).open(ready.state.launch_id) as handle:
                assert handle.terminate()
                assert gate.channel.recv(1) == b'F'
                # When stop is repeated after Runtime and its loop have physically drained.
                assert handle.wait(0.01) is None
                assert handle.terminate()
                gate.channel.sendall(b'Q')
                # Then the finalizer still runs and the reservation lasts until actual OS exit.
                assert gate.channel.recv(1) == b'A'
                with files.lock('reservation', launch_id=ready.state.launch_id) as held:
                    assert held == CtrlBusy('reservation')
                gate.channel.sendall(b'X')
                assert handle.wait(15) is not None
            exited = gate.child.wait(0)
            assert exited is not None and exited.exit_code == 0
