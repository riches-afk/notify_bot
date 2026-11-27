import asyncio
import os
import signal
from pathlib import Path
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from tests.application.ctrl_command_fixture import ControllerCase
from tests.application.ctrl_pty_fixture import controller_pty


class CtrlAttachedTests(ControllerCase, IsolatedAsyncioTestCase):
    async def test_drains_real_foreground_run_when_ctrl_c_is_requested(self) -> None:
        # Given a provider-free real Runtime with a selected workspace configuration.
        self.select_config()
        credentials = self.workspace / 'runtime/not-ready.json'
        credentials.write_text('{}', encoding='utf-8')
        credentials.chmod(0o600)
        selected = self.invoke('credentials', 'use', str(credentials))
        self.assertEqual(selected.returncode, 0, selected.stderr)
        async with controller_pty(
            self.workspace, ('run', '--environment-only'), self.environment,
        ) as child:
            await child.expect(b'"phase":"running"')

            # When Ctrl-C reaches the owning foreground controller.
            child.interrupt(signal.SIGINT)

            # Then the actual Runtime drains and the terminal is restored before return.
            self.assertEqual(await child.finish(), 0, child.output)
        with open_ctrl_files(self.workspace) as files:
            self.assertIsNone(files.read(CtrlState))
        self.assertTrue((self.workspace / 'runtime/inbox.db').is_file())

    async def test_consumes_selected_credentials_when_attached_run_has_no_override(self) -> None:
        # Given a selected private file which is intentionally not ready credentials.
        self.select_config()
        credentials = self.workspace / 'runtime/not-ready.json'
        credentials.write_text('{}', encoding='utf-8')
        credentials.chmod(0o600)
        selected = self.invoke('credentials', 'use', str(credentials))
        self.assertEqual(selected.returncode, 0, selected.stderr)

        # When the actual legacy Runtime receives the selected run credentials.
        async with controller_pty(self.workspace, ('run',), self.environment) as child:
            result = await child.finish()

        # Then readiness validation fails before creating engine storage.
        self.assertEqual(result, 1, child.output)
        self.assertIn('invalid runtime configuration', child.output)
        self.assertFalse((self.workspace / 'runtime/inbox.db').exists())

    async def test_excludes_start_when_foreground_child_is_in_interpreter_finalizer(self) -> None:
        # Given the real legacy Runtime with a test-only interpreter finalizer gate.
        self.select_config()
        async with controller_pty(
            self.workspace, ('run',), self.environment, harness=True,
        ) as child:
            await child.expect(b'"phase":"running"')
            child.interrupt(signal.SIGINT)
            await child.expect(b'foreground finalizer entered')
            try:
                children_path = Path(
                    f'/proc/{child.process.pid}/task/{child.process.pid}/children',
                )
                children = (await asyncio.to_thread(children_path.read_text)).split()
                self.assertEqual(len(children), 1)
                reservation = (self.workspace / 'runtime/notify_bot_ctrl/foreground.lock').stat()
                with os.scandir(f'/proc/{children[0]}/fd') as descriptors:
                    inherited = any(os.path.samestat(entry.stat(), reservation)
                                    for entry in descriptors)
                self.assertTrue(inherited, 'Child must retain the independent reservation FD')
                # When another controller tries to start after engine cleanup but before OS exit.
                result = await asyncio.to_thread(self.invoke, 'start', '--wait-seconds', '0.1')

                # Then the independent reservation still excludes detached lifecycle admission.
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIsNone(child.process.returncode)
                with open_ctrl_files(self.workspace) as files:
                    self.assertIsNone(files.read(CtrlState))
            finally:
                child.send('release\n')
            self.assertEqual(await child.finish(), 0, child.output)
