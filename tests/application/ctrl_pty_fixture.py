import asyncio
import os
import pty
import signal
import sys
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from tests.application.ctrl_command_fixture import ROOT
from tests.manual.matrix_onboard_process import OnboardProcess


@asynccontextmanager
async def controller_pty(
    workspace: Path, arguments: Sequence[str], environment: Mapping[str, str],
    *, harness: bool = False,
) -> AsyncIterator[OnboardProcess]:
    master, slave = pty.openpty()
    os.set_blocking(master, False)
    try:
        entry = (str(Path(__file__).with_name('ctrl_foreground_harness.py')),) if harness else (
            '-m', 'relay_engine.cli_ctrl',
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable, *entry, '--workspace', str(workspace),
            *arguments, cwd=ROOT, env=environment, stdin=slave, stdout=slave, stderr=slave,
            start_new_session=True,
        )
        child = OnboardProcess(process, master, slave)
        try:
            yield child
        finally:
            if process.returncode is None:
                child.interrupt(signal.SIGTERM)
            async with asyncio.timeout(20):
                await child.exited
    finally:
        os.close(master)
        os.close(slave)
