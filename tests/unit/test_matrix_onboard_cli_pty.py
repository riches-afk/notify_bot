import os
import signal
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.matrix_onboarding import MatrixProvisioning, MatrixReady
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_onboarding_state
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_process import onboard_process
from tests.manual.matrix_state import MatrixFault


class MatrixOnboardCliPtyTests(IsolatedAsyncioTestCase):
    async def test_exits_before_input_when_help_is_requested_on_a_real_pty(self) -> None:
        """Given a real PTY without config; When requesting help; Then exit zero without input."""
        environment = {**os.environ, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"}

        async with onboard_process(("--help",), environment) as child:
            self.assertEqual(await child.finish(), 0)

    async def test_publishes_ready_when_only_login_and_room_are_supplied(self) -> None:
        """Given verified TLS and idle peers; When using the actual PTY script; Then ready."""
        async with (
            onboard_scenario() as fixture,
            onboard_process(fixture.arguments(), fixture.environment()) as child,
        ):
            await fixture.login(child)
            self.assertEqual(await child.finish(), 0)
            self.assertIsInstance(read_matrix_onboarding_state(fixture.credentials), MatrixReady)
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

    async def test_stays_nonready_when_authenticated_room_sync_is_denied(self) -> None:
        """Given a denied sync; When onboarding; Then run cannot consume incomplete credentials."""
        async with onboard_scenario() as fixture:
            fixture.server.faults["sync"] = MatrixFault(status=403)
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                await fixture.login(child)
                self.assertEqual(await child.finish(), 1)
                self.assertIsInstance(read_matrix_onboarding_state(fixture.credentials),
                                      MatrixProvisioning)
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
