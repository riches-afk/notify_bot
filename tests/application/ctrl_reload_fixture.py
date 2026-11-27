import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from relay_engine.application.ctrl_start import ManagedStart, StartRequest, StartResult
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.application.ctrl_start_fixture import minimal_config


@contextmanager
def running(files: CtrlFiles) -> Iterator[tuple[CtrlProcesses, StartResult]]:
    processes = CtrlProcesses(files)
    try:
        result = asyncio.run(ManagedStart(files, processes).start(StartRequest(
            minimal_config(Path(files.workspace.path)), wait_seconds=15,
        )))
        assert result.ready
        yield processes, result
    finally:
        state = files.read(CtrlState)
        if state is not None:
            stopped = asyncio.run(ManagedStop(files, processes).stop(wait_seconds=15))
            assert stopped.stopped, stopped
        processes.reap()


def launches(files: CtrlFiles) -> set[str]:
    return {path.name for path in
            (Path(files.workspace.path) / 'runtime/notify_bot_ctrl/launches').iterdir()}


def matrix_candidate(workspace: Path) -> tuple[Path, Path]:
    config = workspace / 'runtime/matrix.yaml'
    config.write_text(json.dumps({
        'schema_version': 1, 'storage': {'sqlite_path': str(workspace / 'runtime/inbox.db')},
        'clients': [{'id': 'matrix', 'plugin': 'matrix_e2ee', 'options': {
            'crypto_store_path': str(workspace / 'runtime/crypto'),
            'homeserver_env': 'RELOAD_SERVER', 'user_id_env': 'RELOAD_USER',
            'device_id_env': 'RELOAD_DEVICE', 'access_token_env': 'RELOAD_TOKEN',
            'pickle_key_env': 'RELOAD_PICKLE',
        }}], 'targets': [{'id': 'room', 'client_id': 'matrix',
                         'destination': {'url_env': 'RELOAD_ROOM'}}],
    }))
    credentials = workspace / 'runtime/ready.json'
    credentials.write_text(json.dumps({
        'schema_version': 2, 'phase': 'ready', 'client_id': 'matrix', 'target_id': 'room',
        'homeserver': 'https://matrix.example.org', 'user_id': '@bot:example.org',
        'device_id': 'ENGINE', 'access_token': 'reload-private-token',
        'pickle_key': 'reload-private-pickle-' * 3, 'room_id': '!room:example.org',
        'crypto_store_path': str(workspace / 'runtime/crypto'),
    }))
    credentials.chmod(0o600)
    credentials.with_name('.ready.json.onboarding.lock').touch(mode=0o600)
    return config, credentials
