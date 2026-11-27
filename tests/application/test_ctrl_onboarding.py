import asyncio
import signal
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.ctrl_state import CtrlSettings, CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from tests.application.ctrl_pty_fixture import controller_onboarding_scenario as onboard_scenario
from tests.application.ctrl_pty_fixture import controller_pty, controller_scenario


class CtrlOnboardingTests(IsolatedAsyncioTestCase):
    async def test_saves_default_when_explicit_tofu_login_finishes_in_real_terminal(self) -> None:
        # Given real loopback TLS/native peers and an explicit credentials output.
        async with onboard_scenario() as fixture:
            workspace, arguments, environment = controller_scenario(fixture)

            # When login and omitted-mode resume use the real controller entrypoint.
            async with controller_pty(workspace, ('matrix', 'login', *arguments,
                                                  '--trust-mode', 'tofu'), environment) as child:
                await fixture.login(child)
                self.assertEqual(await child.finish(), 0, child.output)
                fixture.assert_private_output(child)
            ready = read_matrix_credentials(fixture.credentials)
            resumed_arguments = tuple('--credentials' if word == '--matrix-credentials' else word
                                      for word in arguments)
            async with controller_pty(workspace, ('matrix', 'resume', *resumed_arguments),
                                      environment) as resumed:
                self.assertEqual(await resumed.finish(), 0, resumed.output)
                fixture.assert_private_output(resumed)

            # Then preserve identity/store, select only the reference, and never start Runtime.
            self.assertEqual(read_matrix_credentials(fixture.credentials), ready)
            self.assertEqual(fixture.server.login_count, 1)
            with open_ctrl_files(workspace) as files:
                settings = files.read(CtrlSettings)
                assert settings is not None
                self.assertEqual(settings.selected_credentials, str(fixture.credentials.resolve()))
                self.assertIsNone(files.read(CtrlState))
            fixture.assert_passive()

    async def test_preserves_sas_when_fresh_login_omits_trust_mode(self) -> None:
        # Given one actual native SAS peer and no explicit mode.
        async with onboard_scenario() as fixture:
            workspace, arguments, environment = controller_scenario(fixture)
            tasks: list[asyncio.Task[None]] = []

            # When the real foreground child completes native comparison.
            async with controller_pty(workspace, ('matrix', 'login', *arguments),
                                      environment) as child:
                try:
                    await fixture.login(child)
                    tasks.append(await fixture.comparison(child, fixture.peers[0]))
                    child.send('yes\n')
                    self.assertEqual(await child.finish(), 0, child.output)
                    await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)

            # Then default mode remains SAS and no room messages or Runtime work occur.
            self.assertEqual(read_matrix_credentials(fixture.credentials).schema_version, 1)
            fixture.assert_private_output(child)
            fixture.assert_passive()

    async def test_restores_terminal_when_hidden_password_is_interrupted(self) -> None:
        # Given canonical PTY input with echo hidden by existing onboarding.
        async with onboard_scenario(peers=0) as fixture:
            workspace, arguments, environment = controller_scenario(fixture)
            async with controller_pty(workspace, ('matrix', 'login', *arguments),
                                      environment) as child:
                await child.expect(b'user ID: ')
                child.send(fixture.server.account('sender').user_id + '\n')
                await child.expect(b'[y/N]: ')
                child.send('yes\n')
                await child.expect(b'Password: ')
                child.send('ctrl-password-canary')

                # When Ctrl-C requests cancellation through the owning controller.
                child.interrupt(signal.SIGINT)

                # Then physical exit restores terminal state and publishes no successful default.
                self.assertEqual(await child.finish(), 1, child.output)
                self.assertNotIn('ctrl-password-canary', child.output)
            self.assertEqual(fixture.server.login_attempt_count, 0)
            with open_ctrl_files(workspace) as files:
                self.assertIsNone(files.read(CtrlSettings))
                self.assertIsNone(files.read(CtrlState))
            fixture.assert_passive()

    async def test_rejects_implicit_output_when_session_selected_credentials_exist(self) -> None:
        # Given an outer run default and no explicit onboarding output option.
        async with onboard_scenario(peers=0) as fixture:
            workspace, arguments, environment = controller_scenario(fixture)
            words = ('--matrix-credentials', str(fixture.credentials.resolve()),
                     'matrix', 'login', '-c', arguments[1])

            # When login attempts to inherit that default.
            async with controller_pty(workspace, words, environment) as child:
                result = await child.finish()

            # Then syntax fails before a password or credential write.
            self.assertEqual(result, 2, child.output)
            self.assertNotIn('Password:', child.output)
            self.assertFalse(fixture.credentials.exists())
            self.assertEqual(fixture.server.request_count, 0)
