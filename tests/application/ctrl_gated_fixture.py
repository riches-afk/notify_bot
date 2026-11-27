import socket
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from relay_engine.application.ctrl_start import ManagedStart, StartRequest, StartResult
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_state import CtrlChild, CtrlState, CtrlStopRequest
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock
from relay_engine.infrastructure.ctrl_process import CtrlProcesses, OwnedChild


@dataclass(frozen=True, slots=True)
class GatedStart:
    starter: ManagedStart
    request: StartRequest
    result: StartResult
    channel: socket.socket
    child: OwnedChild


@contextmanager
def gated_start(files: CtrlFiles, request: StartRequest) -> Iterator[GatedStart]:
    import asyncio

    original = subprocess.Popen
    children: list[OwnedChild] = []
    listener = socket.socket(socket.AF_UNIX)
    listener.settimeout(15)

    def spawn(
        args: Sequence[str], *, cwd: str, env: Mapping[str, str], stdin: int,
        stdout: int, stderr: int, shell: bool, close_fds: bool,
        pass_fds: tuple[int, ...], start_new_session: bool,
    ) -> subprocess.Popen[bytes]:
        with files._directory(args[7]) as directory:
            listener.bind(f'/proc/self/fd/{directory}/gate.sock')
        listener.listen(1)
        script = Path(__file__).with_name('ctrl_gated_child.py').absolute()
        child = original(
            [*args[:2], str(script), *args[4:]], cwd=cwd, env=env, stdin=stdin,
            stdout=stdout, stderr=stderr, shell=shell, close_fds=close_fds,
            pass_fds=pass_fds, start_new_session=start_new_session,
        )
        children.append(OwnedChild(child))
        return child

    processes = CtrlProcesses(files)
    starter = ManagedStart(files, processes)
    channel: socket.socket | None = None
    try:
        with patch('relay_engine.infrastructure.ctrl_spawn.subprocess.Popen', spawn):
            result = asyncio.run(starter.start(request))
        channel, _ = listener.accept()
        channel.settimeout(15)
        yield GatedStart(starter, request, result, channel, children[0])
    finally:
        state = files.read(CtrlState)
        alive = bool(children) and children[0].wait(0) is None
        if state is not None and alive:
            with files.lock() as lock:
                assert isinstance(lock, CtrlLock)
                files.write(CtrlStopRequest(
                    version=1, workspace=files.workspace, launch_id=state.launch_id,
                    operation_id='cleanup', requested_at_ms=1,
                ), lock)
            if files.read(CtrlChild, launch_id=state.launch_id) is not None:
                try:
                    with processes.open(state.launch_id) as handle:
                        handle.terminate()
                except ProcessError as error:
                    if error.category not in ('identity', 'exited'):
                        raise
        if channel is None and alive:
            channel, _ = listener.accept()
        if channel is not None and alive:
            channel.sendall(b'RX')
        if channel is not None:
            channel.close()
        listener.close()
        for child in children:
            assert child.wait(20) is not None
