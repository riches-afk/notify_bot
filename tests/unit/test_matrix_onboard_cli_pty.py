import asyncio
import os
import signal
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.matrix_onboarding import MatrixReady, MatrixVerifying
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_onboarding_state
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_process import onboard_process


class MatrixOnboardCliPtyTests(IsolatedAsyncioTestCase):
    async def test_exits_before_input_when_help_is_requested_on_a_real_pty(self) -> None:
        """Given a real PTY without config; When requesting help; Then exit zero without input."""
        environment = {**os.environ, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"}

        async with onboard_process(("--help",), environment) as child:
            self.assertEqual(await child.finish(), 0)

    async def test_publishes_ready_when_password_and_native_emoji_are_confirmed(self) -> None:
        """Given verified TLS and native peers; When using the actual PTY script; Then ready."""
        async with onboard_scenario() as fixture:
            peer = fixture.peers[0]
            peer.confirm_release.clear()
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                await fixture.login(child)
                remote = await fixture.comparison(child, peer)
                try:
                    self.assertIsInstance(read_matrix_onboarding_state(fixture.credentials),
                                          MatrixVerifying)
                    child.send("yes\n")
                    await child.expect(b"waiting for peer MAC")
                    async with asyncio.timeout(5):
                        await peer.local_mac_received.wait()
                    self.assertFalse(peer.confirmed.is_set())
                    self.assertIsNone(child.process.returncode)
                    self.assertIsInstance(read_matrix_onboarding_state(fixture.credentials),
                                          MatrixVerifying)
                    peer.confirm_release.set()
                    self.assertEqual(await child.finish(), 0)
                    await remote
                finally:
                    remote.cancel()
                    await asyncio.gather(remote, return_exceptions=True)
                self.assertIsInstance(read_matrix_onboarding_state(fixture.credentials),
                                      MatrixReady)
                fixture.assert_private_output(child)
                fixture.assert_passive()

    async def test_refuses_login_when_mxid_is_invalid(self) -> None:
        """Given an invalid MXID; When typed into the script; Then no discovery/login occurs."""
        async with (
            onboard_scenario(peers=0) as fixture,
            onboard_process(fixture.arguments(), fixture.environment()) as child,
        ):
            await child.expect(b"user ID: ")
            child.send("invalid-user\n")
            self.assertEqual(await child.finish(), 1)
            self.assertEqual(fixture.server.login_attempt_count, 0)
            self.assertFalse(fixture.server.onboarding_records)
            self.assertFalse(fixture.credentials.exists())
            fixture.assert_private_output(child)
            fixture.assert_passive()

    async def test_refuses_password_when_origin_consent_is_denied(self) -> None:
        """Given discovery; When origin consent is denied; Then never ask for a password."""
        async with (
            onboard_scenario(peers=0) as fixture,
            onboard_process(fixture.arguments(), fixture.environment()) as child,
        ):
            await child.expect(b"user ID: ")
            child.send(fixture.server.account("sender").user_id + "\n")
            await child.expect(b"[y/N]: ")
            child.send("no\n")
            self.assertEqual(await child.finish(), 1)
            self.assertEqual(fixture.server.login_attempt_count, 0)
            self.assertFalse(fixture.credentials.exists())
            self.assertNotIn("Password:", child.output)
            fixture.assert_private_output(child)
            fixture.assert_passive()

    async def test_stays_nonready_when_operator_rejects_wrong_emoji(self) -> None:
        """Given a real native challenge; When operator rejects it; Then it is not consumed."""
        async with onboard_scenario() as fixture:
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                await fixture.login(child)
                remote = await fixture.comparison(child, fixture.peers[0])
                try:
                    child.send("no\n")
                    self.assertEqual(await child.finish(), 1)
                    await remote
                finally:
                    remote.cancel()
                    await asyncio.gather(remote, return_exceptions=True)
                self.assertIsInstance(read_matrix_onboarding_state(fixture.credentials),
                                      MatrixVerifying)
                fixture.assert_private_output(child)
                fixture.assert_passive()
            async with onboard_process(
                ("run", "-c", str(fixture.config_path), "--matrix-credentials",
                 str(fixture.credentials)), fixture.environment(), script=False,
            ) as engine:
                self.assertEqual(await engine.finish(), 1)
                fixture.assert_private_output(engine)
                fixture.assert_passive()

    async def test_restores_terminal_when_repeated_signals_interrupt_hidden_password(self) -> None:
        """Given hidden password input; When signals interrupt; Then echo restores and no login."""
        async with (
            onboard_scenario(peers=0) as fixture,
            onboard_process(fixture.arguments(), fixture.environment()) as child,
        ):
            await child.expect(b"user ID: ")
            child.send(fixture.server.account("sender").user_id + "\n")
            await child.expect(b"[y/N]: ")
            child.send("yes\n")
            await child.expect(b"Password: ")
            child.send("hidden-interruption-canary")
            child.interrupt(signal.SIGINT)
            child.interrupt(signal.SIGTERM)
            self.assertEqual(await child.finish(), 1)
            self.assertNotIn("hidden-interruption-canary", child.output)
            self.assertEqual(fixture.server.login_attempt_count, 0)
            fixture.assert_passive()
