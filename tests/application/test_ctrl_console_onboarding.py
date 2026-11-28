import json
import os
import shlex
import signal
import termios
from contextlib import suppress
from pathlib import Path
from unittest import IsolatedAsyncioTestCase

import anyio

from relay_engine.domain.ctrl_state import CtrlSettings, CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from tests.application.ctrl_pty_fixture import controller_onboarding_scenario as onboard_scenario
from tests.application.ctrl_pty_fixture import controller_pty, controller_scenario


def save_receipt(workspace: Path, recording: bytearray, name: str) -> None:
    root = Path(os.environ.get('CTRL_T7B_EVIDENCE', workspace))
    (root / (name + '.ansi')).write_bytes(recording)


class CtrlConsoleOnboardingTests(IsolatedAsyncioTestCase):
    async def test_preserves_default_sas_when_login_returns_to_the_real_repl(self) -> None:
        # Given a real native SAS peer and no explicit trust-mode override.
        async with onboard_scenario() as fixture:
            workspace, arguments, environment = controller_scenario(fixture)
            environment.update(TERM='xterm-256color', PROMPT_TOOLKIT_NO_CPR='1')
            async with controller_pty(workspace, (), environment) as child:
                await child.expect(b'notify>')
                child.send(shlex.join(('matrix', 'login', *arguments)) + '\r')
                await fixture.login(child)
                comparison = await fixture.comparison(child, fixture.peers[0])
                try:
                    # When the actual foreground flow completes native comparison and drain.
                    child.send('yes\n')
                    await child.expect(b'notify>')
                    await comparison
                    child.send('exit\r')
                    # Then SAS identity remains v1 and the restored console exits normally.
                    self.assertEqual(await child.finish(), 0, child.output)
                    self.assertEqual(read_matrix_credentials(fixture.credentials).schema_version, 1)
                    fixture.assert_private_output(child)
                    save_receipt(workspace, child.recording, 'onboarding-sas-success')
                finally:
                    comparison.cancel()
                    with suppress(anyio.get_cancelled_exc_class()):
                        await comparison
            fixture.assert_passive()

    async def test_returns_to_prompt_when_hidden_password_input_is_cancelled(self) -> None:
        # Given the real REPL and the existing verified loopback onboarding fixture.
        async with onboard_scenario(peers=0) as fixture:
            workspace, arguments, environment = controller_scenario(fixture)
            environment.update(TERM='xterm-256color', PROMPT_TOOLKIT_NO_CPR='1')
            async with controller_pty(workspace, (), environment) as child:
                await child.expect(b'notify>')
                child.send(shlex.join(('matrix', 'login', *arguments)) + '\r')
                await child.expect(b'user ID: ')
                child.send(fixture.server.account('sender').user_id + '\n')
                await child.expect(b'[y/N]: ')
                child.send('yes\n')
                await child.expect(b'Password: ')
                attributes = termios.tcgetattr(child.slave)
                self.assertTrue(attributes[3] & termios.ICANON)
                self.assertFalse(attributes[3] & termios.ECHO)
                # When cancellation reaches the foreground child after renderer release.
                child.send('T7B_PASSWORD_CANARY')
                child.interrupt(signal.SIGINT)
                await child.expect(b'Interrupted: not completed')
                await child.expect(b'notify>')
                child.send('help logs\r')
                await child.expect(b'notify_bot_ctrl logs')
                await child.expect(b'notify>')
                child.send('exit\r')
                # Then the actual console remains usable and hidden input never persists.
                self.assertEqual(await child.finish(), 0, child.output)
                self.assertNotIn('T7B_PASSWORD_CANARY', child.output)
                self.assertEqual(fixture.server.login_attempt_count, 0)
                with open_ctrl_files(workspace) as files:
                    self.assertIsNone(files.read(CtrlSettings))
                    self.assertIsNone(files.read(CtrlState))
                history = (workspace / 'runtime/notify_bot_ctrl/history.jsonl').read_bytes()
                self.assertNotIn(b'T7B_PASSWORD_CANARY', history)
                save_receipt(workspace, child.recording, 'onboarding-password-cancel')
            fixture.assert_passive()

    async def test_updates_selected_credentials_when_foreground_login_succeeds_in_repl(
        self,
    ) -> None:
        # Given a different outer credential default and explicit canonical onboarding output.
        async with onboard_scenario() as fixture:
            workspace, arguments, environment = controller_scenario(fixture)
            environment.update(TERM='xterm-256color', PROMPT_TOOLKIT_NO_CPR='1')
            async with controller_pty(workspace, ('--matrix-credentials', 'runtime/missing.json'),
                                      environment) as child:
                await child.expect(b'notify>')
                child.send(shlex.join(('matrix', 'login', *arguments,
                                      '--trust-mode', 'tofu')) + '\r')
                await fixture.login(child)
                await child.expect(b'notify>')
                # When a following preflight consumes the updated session credential reference.
                child.send(shlex.join(('config', 'preflight', '-c',
                                      str(fixture.config_path))) + '\r')
                await child.expect(b'local preflight passed')
                await child.expect(b'notify>')
                child.send('exit\r')
                # Then one real login succeeded, identity is ready, and only paths were selected.
                self.assertEqual(await child.finish(), 0, child.output)
                fixture.assert_private_output(child)
                self.assertEqual(read_matrix_credentials(fixture.credentials).phase, 'ready')
                self.assertEqual(fixture.server.login_count, 1)
                with open_ctrl_files(workspace) as files:
                    settings = files.read(CtrlSettings)
                    assert settings is not None
                    self.assertEqual(settings.selected_credentials,
                                     str(fixture.credentials.resolve()))
                    self.assertIsNone(files.read(CtrlState))
                history = workspace / 'runtime/notify_bot_ctrl/history.jsonl'
                lines = [json.loads(line)['line'] for line in history.read_bytes().splitlines()]
                self.assertNotIn('matrix login', lines)
                save_receipt(workspace, child.recording, 'onboarding-tofu-success')
            fixture.assert_passive()
