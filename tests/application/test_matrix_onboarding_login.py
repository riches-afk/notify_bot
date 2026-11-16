import asyncio
import logging
from unittest.mock import patch

from aiohttp import web

from relay_engine.application.matrix_onboarding_login import login_matrix_onboarding
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import (
    MatrixAuthenticated,
    MatrixLoginPending,
    MatrixOnboardingError,
    MatrixProvisioning,
    MatrixVerifying,
)
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_onboarding_login_fixture import MatrixOnboardingLoginFixture
from tests.manual.matrix_state import MatrixFault


class MatrixOnboardingLoginTests(MatrixOnboardingLoginFixture):
    async def test_retains_provisioning_when_confirmed_password_login_is_provisioned(self) -> None:
        """Given an account; When onboarding; Then retain one engine identity, never ready."""
        phases: list[str] = []
        with open_matrix_onboarding(self.credentials, self.crypto) as files:
            original = files.write

            def write(state: MatrixLoginPending | MatrixAuthenticated
                      | MatrixProvisioning | MatrixVerifying) -> None:
                phases.append(state.phase)
                original(state)

            with patch.object(files, "write", write):
                result = await login_matrix_onboarding(
                    self.binding, files, self.prompts, trust_mode="tofu",
                )
        self.assertIsInstance(result, MatrixProvisioning)
        self.assertEqual(self.state(), result)
        self.assertEqual(phases, ["login_pending", "authenticated", "provisioning"])
        self.assertEqual(self.prompts.calls, ["user_id", "confirm", "password", "room_id"])
        self.assertEqual(self.server.login_count, 1)
        self.assertEqual(len(self.server.identities), 1)
        self.assertEqual([record.kind for record in self.server.records],
                         ["whoami", "query", "whoami", "query", "upload"])
        with open_matrix_state(result.connection(), self.crypto) as state:
            remote = self.server.device_keys[(result.user_id, result.device_id)]
            self.assertEqual((state.identity.ed25519, state.identity.curve25519),
                             (remote.keys[f"ed25519:{result.device_id}"],
                              remote.keys[f"curve25519:{result.device_id}"]))
        self.assertNotIn(self.account.password, self.credentials.read_text())
        self.assert_no_sends()

    async def test_persists_token_when_upload_response_is_still_held(self) -> None:
        """Given an upload gate; When keys reach HTTP; Then credentials are already durable."""
        fault = MatrixFault(hold=True)
        self.server.faults["upload"] = fault
        with open_matrix_onboarding(self.credentials, self.crypto) as files:
            task = asyncio.create_task(login_matrix_onboarding(
                self.binding, files, self.prompts, trust_mode="tofu",
            ))
            try:
                async with asyncio.timeout(3):
                    await fault.entered.wait()
                retained = self.state()
                self.assertIsInstance(retained, MatrixProvisioning)
                self.assertEqual((retained.user_id, retained.device_id, retained.access_token),
                                 (self.account.user_id, "ONBOARD1",
                                  next(iter(self.server.identities))))
                self.assertGreaterEqual(len(retained.pickle_key), 64)
                self.assertTrue((self.crypto / "crypto.db").is_file())
            finally:
                fault.release.set()
                await task
        self.assert_no_sends()

    async def test_refuses_password_when_origin_is_unsafe(self) -> None:
        """Given HTTP discovery; When onboarding; Then neither consent nor password is requested."""
        self.server.discovery_origin = "http://127.0.0.1:9"
        with (open_matrix_onboarding(self.credentials, self.crypto) as files,
              self.assertRaises(MatrixSessionError)):
            await login_matrix_onboarding(self.binding, files, self.prompts, trust_mode="tofu")
        self.assertEqual(self.prompts.calls, ["user_id"])
        self.assertEqual(self.server.login_attempt_count, 0)
        self.assertFalse(self.credentials.exists())

    async def test_refuses_password_when_origin_confirmation_is_denied(self) -> None:
        """Given denied origin consent; When onboarding; Then no password or login follows."""
        self.prompts.consent = False
        with (open_matrix_onboarding(self.credentials, self.crypto) as files,
              self.assertRaises(MatrixOnboardingError)):
            await login_matrix_onboarding(self.binding, files, self.prompts, trust_mode="tofu")
        self.assertEqual(self.prompts.calls, ["user_id", "confirm"])
        self.assertEqual([record.kind for record in self.server.onboarding_records], ["discovery"])
        self.assertFalse(self.credentials.exists())

    async def test_preserves_uncertain_login_when_returned_user_does_not_match(self) -> None:
        """Given a mismatched response; When onboarding; Then never persist or provision it."""
        original = self.server._login

        async def mismatched(request: web.Request) -> web.Response:
            response = await original(request)
            assert response.text is not None
            response.text = response.text.replace("@sender:", "@different:")
            return response

        with (patch.object(self.server, "_login", mismatched),
              open_matrix_onboarding(self.credentials, self.crypto) as files,
              self.assertRaises(MatrixOnboardingError)):
            await login_matrix_onboarding(self.binding, files, self.prompts, trust_mode="tofu")
        self.assertIsInstance(self.state(), MatrixLoginPending)
        self.assertFalse(self.crypto.exists())
        self.assertEqual(self.server.login_count, 1)
        self.assert_no_sends()

    async def test_omits_secrets_when_onboarding_runs_with_debug_logging(self) -> None:
        """Given DEBUG logging; When onboarding; Then no credentials or password reach logs."""
        with self.assertLogs(level="DEBUG") as captured:
            result = await self.login()
            logging.getLogger("onboarding-test").debug("probe completed")
        output = "\n".join(captured.output)
        for private in (self.account.password, result.access_token, result.pickle_key,
                        self.server.url, result.room_id):
            assert private is not None
            self.assertNotIn(private, output)
        password = self.account.password.encode()
        self.assertNotIn(password, self.credentials.read_bytes())
        self.assertNotIn(password, (self.crypto / "crypto.db").read_bytes())
