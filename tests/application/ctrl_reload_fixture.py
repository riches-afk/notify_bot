import asyncio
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
