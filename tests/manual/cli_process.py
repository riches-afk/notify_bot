import asyncio
import math
import signal
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Final

from tests.manual.process_rss import PidRss


@dataclass(frozen=True, slots=True)
class ChildLimits:
    deadline_seconds: float = 1800
    shutdown_seconds: float = 5
    sample_interval_seconds: float = 0.05
    tail_bytes: int = 8192

    def __post_init__(self) -> None:
        if any(not math.isfinite(value) or value <= 0 for value in (
            self.deadline_seconds, self.shutdown_seconds, self.sample_interval_seconds,
        )) or type(self.tail_bytes) is not int or not 1 <= self.tail_bytes <= 65536:
            raise AssertionError("child time budgets must be positive and tails in 1..65536")


DEFAULT_LIMITS: Final = ChildLimits()


@dataclass(frozen=True, slots=True)
class OutputTail:
    stdout: bytes
    stderr: bytes


def relay_command(config: Path) -> tuple[str, ...]:
    return "-m", "relay_engine", "run", "-c", str(config)


async def _settle[Result](task: asyncio.Task[Result]) -> tuple[Result, bool]:
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
    return task.result(), interrupted


class PythonChild:
    """Own one Python PID; force-kill after its runtime or cleanup deadline is not a clean stop."""

    def __init__(
        self, process: asyncio.subprocess.Process, paths: tuple[Path, Path], limits: ChildLimits,
    ) -> None:
        self._process = process
        self.stdout_path, self.stderr_path = paths
        self.limits = limits
        self.started = monotonic()
        self.rss = PidRss(process.pid, self.started)
        self.forced_kill = False
        self.deadline_expired = False
        self.signals_sent = 0
        self._stop_requested = False
        self._output: OutputTail | None = None
        self._ended: float | None = None
        self._termination: asyncio.Task[None] | None = None
        self._waiter = asyncio.create_task(process.wait())
        self._sampler = asyncio.create_task(self._sample())
        self._watcher = asyncio.create_task(self._watch())

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def returncode(self) -> int | None:
        return self._process.returncode

    @property
    def elapsed_seconds(self) -> float:
        return (monotonic() if self._ended is None else self._ended) - self.started

    @property
    def unexpected_exit(self) -> bool:
        return self.returncode is not None and not self._stop_requested

    def ensure_running(self) -> None:
        if self.returncode is not None:
            raise AssertionError(
                f"owned child exited: code={self.returncode}, tail={self.tail()!r}",
            )

    def send_signal(self, number: signal.Signals) -> None:
        self.ensure_running()
        self._process.send_signal(number)
        self._stop_requested = True
        self.signals_sent += 1

    def tail(self) -> OutputTail:
        if self._output is not None:
            return self._output

        def read_tail(path: Path) -> bytes:
            with path.open("rb") as output:
                output.seek(0, 2)
                output.seek(max(0, output.tell() - self.limits.tail_bytes))
                return output.read(self.limits.tail_bytes)

        return OutputTail(read_tail(self.stdout_path), read_tail(self.stderr_path))

    async def wait(self) -> int:
        return await asyncio.shield(self._waiter)

    async def _sample(self) -> None:
        while self.returncode is None:
            self.rss.sample()
            try:
                async with asyncio.timeout(self.limits.sample_interval_seconds):
                    await self.wait()
            except TimeoutError:
                continue

    async def _watch(self) -> None:
        try:
            async with asyncio.timeout(self.limits.deadline_seconds):
                await self.wait()
        except TimeoutError:
            self.deadline_expired = True
            await self._stop()
        finally:
            self._ended = monotonic()

    async def _terminate(self) -> None:
        if self.returncode is None:
            self.send_signal(signal.SIGTERM)
            try:
                async with asyncio.timeout(self.limits.shutdown_seconds):
                    await self.wait()
            except TimeoutError:
                if self.returncode is None:
                    self.forced_kill = True
                    self._process.kill()
                await self.wait()

    async def _stop(self) -> None:
        if self._termination is None:
            self._termination = asyncio.create_task(self._terminate())
        await asyncio.shield(self._termination)

    async def aclose(self) -> None:
        await self._stop()
        await self._watcher
        await self._sampler
        self._output = self.tail()


@asynccontextmanager
async def python_child(
    arguments: tuple[str, ...], *, cwd: Path, environment: Mapping[str, str],
    limits: ChildLimits = DEFAULT_LIMITS, pass_fds: tuple[int, ...] = (),
) -> AsyncIterator[PythonChild]:
    """Spool stdout/stderr to owned disk; retain only tails after exit and always reap this PID.

    Context exit sends TERM and allows shutdown_seconds before fixture-only KILL. The independent
    deadline_seconds watchdog also stops a child while its caller is still waiting. Environment
    and cwd are explicit; use relay_command(config) only once the Runtime integration is ready.
    """
    with TemporaryDirectory(prefix="phase7-child-") as directory:
        paths = Path(directory) / "stdout.log", Path(directory) / "stderr.log"
        with paths[0].open("wb") as stdout, paths[1].open("wb") as stderr:
            starting = asyncio.create_task(asyncio.create_subprocess_exec(
                sys.executable, *arguments, cwd=cwd, env=environment,
                stdin=asyncio.subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                pass_fds=pass_fds,
            ))
            try:
                process = await asyncio.shield(starting)
            except asyncio.CancelledError:
                process, _ = await _settle(starting)
                child = PythonChild(process, paths, limits)
                await _settle(asyncio.create_task(child.aclose()))
                raise
            child = PythonChild(process, paths, limits)
            try:
                yield child
            finally:
                _, interrupted = await _settle(asyncio.create_task(child.aclose()))
                if interrupted:
                    raise asyncio.CancelledError
