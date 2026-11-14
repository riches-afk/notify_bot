import asyncio
import os
import pty
import signal
import sys
import termios
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager


class OnboardProcess:
    def __init__(self, process: asyncio.subprocess.Process, master: int, slave: int) -> None:
        self.process = process
        self.master = master
        self.slave = slave
        self.original = termios.tcgetattr(slave)
        self.recording = bytearray()
        self.position = 0
        self.exited = asyncio.create_task(process.wait())
        self.forced = False

    @property
    def output(self) -> str:
        return self.recording.decode("utf-8", errors="replace")

    def _drain(self) -> None:
        while True:
            try:
                chunk = os.read(self.master, 8192)
            except BlockingIOError:
                return
            if not chunk:
                return
            self.recording.extend(chunk)
            if len(self.recording) > 65536:
                raise AssertionError("Terminal evidence exceeded its test-only bound")

    async def expect(self, marker: bytes) -> None:
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(15):
            while True:
                self._drain()
                index = self.recording.find(marker, self.position)
                if index >= 0:
                    self.position = index + len(marker)
                    return
                if self.exited.done():
                    raise AssertionError("Script exited before the expected interaction")
                readable: asyncio.Future[None] = loop.create_future()

                def available(ready: asyncio.Future[None] = readable) -> None:
                    if not ready.done():
                        ready.set_result(None)

                loop.add_reader(self.master, available)
                try:
                    await asyncio.wait((readable, self.exited),
                                       return_when=asyncio.FIRST_COMPLETED)
                finally:
                    loop.remove_reader(self.master)
                    readable.cancel()

    def send(self, value: str) -> None:
        raw = value.encode("utf-8")
        assert os.write(self.master, raw) == len(raw)

    def interrupt(self, signum: signal.Signals = signal.SIGINT) -> None:
        if self.process.returncode is None:
            self.process.send_signal(signum)

    async def finish(self) -> int:
        async with asyncio.timeout(15):
            result = await asyncio.shield(self.exited)
        self._drain()
        assert termios.tcgetattr(self.slave) == self.original, "Terminal state was not restored"
        assert not self.forced, "Script required forced termination"
        return result


@asynccontextmanager
async def onboard_process(
    arguments: Sequence[str], environment: Mapping[str, str],
    *, script: bool = True,
) -> AsyncIterator[OnboardProcess]:
    master, slave = pty.openpty()
    os.set_blocking(master, False)
    try:
        command = ("scripts/matrix_onboard.py",) if script else ("-m", "relay_engine")
        process = await asyncio.create_subprocess_exec(
            sys.executable, *command, *arguments, stdin=slave, stdout=slave, stderr=slave,
            env=environment, start_new_session=True,
        )
        child = OnboardProcess(process, master, slave)
        try:
            yield child
        finally:
            if process.returncode is None:
                child.forced = True
                process.kill()
            await child.exited
    finally:
        os.close(master)
        os.close(slave)
