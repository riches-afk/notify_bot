import asyncio
import os
import pty
import signal
import sys
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.application.ctrl_command_fixture import ROOT
from tests.manual.matrix_onboard_fixture import OnboardScenario, onboard_scenario
from tests.manual.matrix_onboard_process import OnboardProcess


def _scenario_directory(*, dir: str, prefix: str) -> TemporaryDirectory[str]:
    return TemporaryDirectory(dir=os.environ.get('TMPDIR', 'runtime'),
                              prefix='ctrl-t6a-onboarding-')


@asynccontextmanager
async def controller_onboarding_scenario(*, peers: int = 1) -> AsyncIterator[OnboardScenario]:
    with patch('tests.manual.matrix_onboard_fixture.TemporaryDirectory', _scenario_directory):
        async with onboard_scenario(peers=peers) as fixture:
            yield fixture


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


def controller_scenario(fixture: OnboardScenario) -> tuple[Path, tuple[str, ...], dict[str, str]]:
    workspace = fixture.root.resolve()
    (workspace / 'runtime').mkdir(mode=0o700)
    options = {**fixture.config.clients[0].options,
               'crypto_store_path': str(fixture.crypto.resolve())}
    config = fixture.config.model_copy(update={'clients': (
        fixture.config.clients[0].model_copy(update={'options': options}),
    )})
    fixture.config_path.write_text(config.model_dump_json(), encoding='utf-8')
    arguments = ('-c', str(fixture.config_path.resolve()), '--matrix-credentials',
                 str(fixture.credentials.resolve()), '--target-id', 'room')
    environment = {**fixture.environment(), 'PYTHONPATH': str(ROOT / 'src'),
                   'SSL_CERT_FILE': str(fixture.certificate.resolve())}
    return workspace, arguments, environment
