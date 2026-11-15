from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import (
    MatrixLoginPending,
    MatrixOnboardingError,
    MatrixProvisioning,
    MatrixVerifying,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_onboarding_login_fixture import MatrixOnboardingLoginFixture
from tests.manual.matrix_state import MatrixFault


class MatrixOnboardingLoginModeTests(MatrixOnboardingLoginFixture):
    async def test_preserves_uncertain_v1_when_resume_or_migration_is_requested(self) -> None:
        """Given uncertain SAS login; When resuming or converting; Then no retry or rewrite."""
        self.server.onboarding_faults["login"] = MatrixFault(disconnect=True)
        with self.assertRaises(MatrixSessionError):
            await self.login(trust_mode=None)
        retained = self.state()
        self.assertIsInstance(retained, MatrixLoginPending)
        self.assertEqual(retained.schema_version, 1)
        before = self.credentials.read_bytes(), self.credentials.stat().st_ino
        count = self.server.request_count

        for migration in (False, True):
            with self.subTest(migration=migration), self.assertRaises(MatrixOnboardingError):
                await self.login(resume=True, migrate_tofu=migration, trust_mode=None)

        self.assertEqual((self.credentials.read_bytes(), self.credentials.stat().st_ino), before)
        self.assertEqual(self.server.request_count, count)
        self.assertEqual(self.server.login_count, 1)
        self.assertFalse(self.crypto.exists())

    async def test_reuses_sas_identity_when_upload_failed_before_verifying_checkpoint(self) -> None:
        """Given failed v1 provisioning; When mode-free resume retries; Then retain keys/store."""
        self.server.faults["upload"] = MatrixFault(status=500)
        with self.assertRaises(MatrixSessionError):
            await self.login(trust_mode="sas")
        retained = self.state()
        self.assertIsInstance(retained, MatrixProvisioning)
        assert isinstance(retained, MatrixProvisioning)
        self.assertEqual(retained.schema_version, 1)
        with open_matrix_state(retained.connection(), self.crypto) as state:
            identity = state.identity
        inode = (self.crypto / "crypto.db").stat().st_ino
        self.server.faults.pop("upload")

        resumed = await self.login(resume=True, trust_mode=None)

        self.assertIsInstance(resumed, MatrixVerifying)
        self.assertEqual(resumed.model_dump(exclude={"phase"}),
                         retained.model_dump(exclude={"phase"}))
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        with open_matrix_state(resumed.connection(), self.crypto) as state:
            self.assertEqual(state.identity, identity)
        self.assertEqual(self.server.login_count, 1)
        self.assert_no_sends()
