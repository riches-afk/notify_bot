import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from relay_engine.application.ctrl_lifecycle import LifecycleResult
from relay_engine.application.ctrl_start import ManagedStart, StartRequest
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from tests.application.ctrl_gated_fixture import GatedStart, gated_start
from tests.application.ctrl_start_fixture import minimal_config


@contextmanager
def ready_gate(files: CtrlFiles) -> Iterator[GatedStart]:
    request = StartRequest(minimal_config(Path(files.workspace.path)), wait_seconds=0.01)
    with gated_start(files, request) as gate:
        gate.channel.sendall(b'R')
        ready = asyncio.run(ManagedStart(files, gate.starter.processes).start(
            StartRequest(request.config_path, wait_seconds=15),
        ))
        assert ready.ready
        yield gate


class FalsyCancellation(asyncio.CancelledError):
    def __bool__(self) -> bool:
        return False


async def release_during_wait(stopper: ManagedStop, gate: GatedStart) -> LifecycleResult:
    asyncio.get_running_loop().call_soon(gate.channel.sendall, b'X')
    return await stopper.wait(wait_seconds=15)
