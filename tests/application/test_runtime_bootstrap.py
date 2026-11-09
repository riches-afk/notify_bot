import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

RELAY_PATH = Path(__file__).resolve().parents[2] / "src"


class RuntimeBootstrapTests(IsolatedAsyncioTestCase):
    async def test_handles_repeated_signals_when_foreground_daemon_is_running(self) -> None:
        """Given actual foreground process; When TERM and INT arrive; Then drain and exit zero."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            database = Path(directory) / "relay.db"
            path.write_text(f"schema_version: 1\nstorage:\n  sqlite_path: {database}\n",
                            encoding="utf-8")
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(RELAY_PATH)
            process = await asyncio.create_subprocess_exec(
                "timeout", "--kill-after=5s", "20s", sys.executable, "-c",
                "from pathlib import Path; from relay_engine.bootstrap import run; "
                "import sys; run(Path(sys.argv[1]))", str(path), env=environment,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            phases: list[str] = []
            try:
                assert process.stderr is not None
                async with asyncio.timeout(12):
                    while "running" not in phases:
                        raw = await process.stderr.readline()
                        self.assertTrue(raw, "daemon exited before running")
                        record = json.loads(raw)
                        if record["component"] == "runtime":
                            phases.append(record["phase"])
                process.send_signal(signal.SIGTERM)
                process.send_signal(signal.SIGINT)
                stdout, stderr = await asyncio.wait_for(process.communicate(), 8)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.communicate()

            self.assertEqual(process.returncode, 0, stderr.decode())
            self.assertEqual(stdout, b"")
            records = [json.loads(line) for line in stderr.splitlines()]
            self.assertEqual(records[-1]["phase"], "stopped")

    async def test_installs_signals_before_startup_when_first_await_is_pending(self) -> None:
        """Given immediate startup signal; When bootstrap enters run; Then latch stop, not INT."""
        code = """import os, signal
from pathlib import Path
from relay_engine.application.runtime import Runtime
from relay_engine.bootstrap import run
original = Runtime.run
async def pending(self):
    os.kill(os.getpid(), signal.SIGINT)
    os.kill(os.getpid(), signal.SIGTERM)
    await original(self)
Runtime.run = pending
run(Path('missing-config.yaml'))
print('stopped-before-config')
"""
        with TemporaryDirectory() as directory:
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(RELAY_PATH)
            process = await asyncio.create_subprocess_exec(
                "timeout", "--kill-after=5s", "10s", sys.executable, "-c", code,
                cwd=directory, env=environment, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), 15)

        self.assertEqual((process.returncode, stdout, stderr),
                         (0, b"stopped-before-config\n", b""))

    async def test_serializes_shutdown_when_signal_interrupts_session_admission(self) -> None:
        """Given mid-admission signal; When handled; Then serialize active shutdown on the loop."""
        code = """import asyncio, os, signal, sys
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from relay_engine.application.runtime import Runtime
from relay_engine.application.routing_worker import RoutingWorker
from relay_engine.infrastructure.polling_scheduler import ApsPollingScheduler
from relay_engine.bootstrap import run
stopped = False
original_stop = Runtime.stop
original_run = RoutingWorker.run
original_start = ApsPollingScheduler.start
def stop(self: Runtime) -> None:
    global stopped
    stopped = True
    original_stop(self)
def admission(self: RoutingWorker, *, wait: Callable[[asyncio.Event], Awaitable[None]]
              ) -> Coroutine[None, None, None]:
    os.kill(os.getpid(), signal.SIGTERM)
    return original_run(self, wait=wait)
def start(self: ApsPollingScheduler) -> None:
    assert not stopped, 'session admission was interrupted by reentrant stop'
    original_start(self)
Runtime.stop = stop
RoutingWorker.run = admission
ApsPollingScheduler.start = start
run(Path(sys.argv[1]))
print('serialized-stop')
"""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            database = Path(directory) / "relay.db"
            path.write_text(f"schema_version: 1\nengine: {{shutdown_grace_seconds: 1}}\n"
                            f"storage:\n  sqlite_path: {database}\n", encoding="utf-8")
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(RELAY_PATH)
            process = await asyncio.create_subprocess_exec(
                "timeout", "--kill-after=5s", "10s", sys.executable, "-c", code, str(path),
                cwd=directory, env=environment, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), 15)

        self.assertEqual(process.returncode, 0, stderr.decode())
        self.assertEqual(stdout, b"serialized-stop\n")
