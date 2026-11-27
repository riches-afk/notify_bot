import asyncio
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.ctrl_state import CtrlChild, CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.application.ctrl_command_fixture import ControllerCase


class CtrlCommandStartTests(ControllerCase, IsolatedAsyncioTestCase):
    async def test_reuses_binding_when_real_start_is_called_twice(self) -> None:
        # Given a selected provider-free configuration and an actual one-shot controller.
        self.select_config()
        with open_ctrl_files(self.workspace) as files:
            try:
                # When start reaches real T3 readiness and the controller is reopened.
                first = await asyncio.to_thread(self.invoke, 'start', '--wait-seconds', '10')
                self.assertEqual(first.returncode, 0, first.stderr)
                before = files.read(CtrlState)
                assert before is not None
                repeated = await asyncio.to_thread(self.invoke, 'start', '--wait-seconds', '10')
                attached = await asyncio.to_thread(self.invoke, 'run')

                # Then the exact child remains managed and attached admission is refused.
                self.assertEqual(repeated.returncode, 0, repeated.stderr)
                self.assertEqual(attached.returncode, 1, attached.stderr)
                self.assertEqual(files.read(CtrlState), before)
                child = files.read(CtrlChild, launch_id=before.launch_id)
                assert child is not None
                self.assertEqual(child.status, 'ready')
            finally:
                state = files.read(CtrlState)
                if state is not None:
                    with CtrlProcesses(files).open(state.launch_id) as handle:
                        handle.terminate()
                        exited = await asyncio.to_thread(handle.wait, 20)
                        self.assertIsNotNone(exited)
