from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError, MatrixProvisioning
from tests.application.matrix_onboarding_login_fixture import MatrixOnboardingLoginFixture
from tests.manual.matrix_state import MatrixFault


class MatrixOnboardingTofuLoginTests(MatrixOnboardingLoginFixture):
    async def test_retains_provisioning_when_baseline_has_not_committed(self) -> None:
        """Given a fresh login; When keys are provisioned; Then v2 remains non-verifying."""
        result = await self.login()

        self.assertIsInstance(result, MatrixProvisioning)
        self.assertEqual(result.schema_version, 2)
        self.assertEqual(self.state(), result)
        self.assert_no_sends()

    async def test_rejects_legacy_resume_when_conversion_is_not_explicit(self) -> None:
        """Given retained v1 credentials; When normally resuming; Then do no HTTP or relogin."""
        retained = await self.login()
        self.credentials.write_text(retained.model_dump_json().replace(
            '"schema_version":2', '"schema_version":1',
        ))
        before = self.credentials.read_bytes()
        count = self.server.request_count

        with self.assertRaises(MatrixOnboardingError):
            await self.login(resume=True)

        self.assertEqual(self.credentials.read_bytes(), before)
        self.assertEqual(self.server.request_count, count)
        self.assertEqual(self.server.login_count, 1)

    async def test_rejects_migration_when_legacy_login_ack_is_uncertain(self) -> None:
        """Given v1 login pending; When explicitly migrating; Then never retry the login."""
        self.server.onboarding_faults["login"] = MatrixFault(disconnect=True)
        with self.assertRaises(MatrixSessionError):
            await self.login()
        self.credentials.write_text(self.state().model_dump_json().replace(
            '"schema_version":2', '"schema_version":1',
        ))
        before, count = self.credentials.read_bytes(), self.server.request_count

        with self.assertRaises(MatrixOnboardingError):
            await self.login(resume=True, migrate_tofu=True)

        self.assertEqual(self.credentials.read_bytes(), before)
        self.assertEqual(self.server.request_count, count)
