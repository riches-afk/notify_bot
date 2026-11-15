from typing import Literal, assert_never

from relay_engine.domain.matrix_onboarding import (
    MatrixOnboardingError,
    MatrixProvisioning,
    MatrixReady,
    MatrixVerifying,
)
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding
from relay_engine.infrastructure.matrix_room_tofu import read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture


class MatrixOnboardingModeTests(MatrixOnboardingCompletionFixture):
    async def test_retains_binding_when_v1_migration_omits_explicit_mode(self) -> None:
        """Given v1 verifying; When migration is explicit but mode omitted; Then retain identity."""
        retained = await self.login(trust_mode="sas")
        inode = (self.crypto / "crypto.db").stat().st_ino
        with open_matrix_state(retained.connection(), self.crypto) as state:
            identity = state.identity

        ready = await self.complete(resume=True, migrate_tofu=True, trust_mode=None)

        self.assertEqual(ready.schema_version, 2)
        self.assertEqual(ready.model_dump(exclude={"phase", "schema_version"}),
                         retained.model_dump(exclude={"phase", "schema_version"}))
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            self.assertEqual(state.identity, identity)
            self.assertIsNotNone(read_room_tofu(state.attach_store(), ready.room_id))
        self.assertEqual(self.server.login_count, 1)
        self.assert_passive()

    async def test_enters_verifying_when_fresh_login_omits_mode(self) -> None:
        """Given fresh state; When mode is omitted; Then retained v1 is ready for SAS, not TOFU."""
        retained = await self.login(trust_mode=None)

        self.assertIsInstance(retained, MatrixVerifying)
        self.assertEqual(retained.schema_version, 1)
        self.assertEqual(self.state(), retained)
        self.assert_passive()

    async def test_enters_verifying_when_sas_is_explicit(self) -> None:
        """Given fresh state; When SAS is selected; Then v1 provisioning advances to verifying."""
        retained = await self.login(trust_mode="sas")

        self.assertIsInstance(retained, MatrixVerifying)
        self.assertEqual(retained.schema_version, 1)
        self.assert_passive()

    async def test_stays_provisioning_when_tofu_is_explicit(self) -> None:
        """Given fresh state; When TOFU is selected; Then v2 waits for its initial commit."""
        retained = await self.login(trust_mode="tofu")

        self.assertIsInstance(retained, MatrixProvisioning)
        self.assertEqual(retained.schema_version, 2)
        self.assert_passive()

    async def assert_conflict(self, mode: Literal["sas", "tofu"]) -> None:
        retained = await self.login(trust_mode=mode)
        if isinstance(retained, MatrixProvisioning):
            retained = MatrixVerifying.model_validate({
                **retained.model_dump(), "phase": "verifying",
            })
            with open_matrix_onboarding(self.credentials, self.crypto) as files:
                files.write(retained)
        ready = MatrixReady.model_validate({**retained.model_dump(), "phase": "ready"})
        with open_matrix_onboarding(self.credentials, self.crypto) as files:
            files.write(ready)
        before = self.credentials.read_bytes(), self.credentials.stat().st_ino
        inode = (self.crypto / "crypto.db").stat().st_ino
        count = self.server.request_count
        with open_matrix_state(ready.connection(), self.crypto) as state:
            identity = state.identity

        match mode:
            case "sas":
                opposite: Literal["sas", "tofu"] = "tofu"
            case "tofu":
                opposite = "sas"
            case unreachable:
                assert_never(unreachable)
        with self.assertRaises(MatrixOnboardingError) as raised:
            await self.complete(resume=True, trust_mode=opposite)

        self.assertEqual(raised.exception.reason, "transition")
        self.assertEqual((self.credentials.read_bytes(), self.credentials.stat().st_ino), before)
        self.assertEqual(self.server.request_count, count)
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            self.assertEqual(state.identity, identity)
        self.assertFalse(self.completion_prompts.displayed.is_set())

    async def test_preserves_ready_when_v1_explicit_mode_conflicts(self) -> None:
        """Given v1 ready; When explicit TOFU lacks migration; Then no writes or network occur."""
        await self.assert_conflict("sas")

    async def test_preserves_ready_when_v2_explicit_mode_conflicts(self) -> None:
        """Given v2 ready; When explicit SAS is requested; Then no writes or network occur."""
        await self.assert_conflict("tofu")

    async def test_infers_version_when_login_resumes_without_mode(self) -> None:
        """Given v1 verifying; When mode is omitted on resume; Then retain the entire identity."""
        retained = await self.login(trust_mode="sas")
        inode = (self.crypto / "crypto.db").stat().st_ino
        self.prompts.calls.clear()

        resumed = await self.login(resume=True, trust_mode=None)

        self.assertEqual(resumed, retained)
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        self.assertEqual(self.prompts.calls, [])
        self.assertEqual(self.server.login_count, 1)

    async def test_rejects_migration_when_sas_is_explicit_before_creating_files(self) -> None:
        """Given no state; When migration conflicts with SAS; Then reject before file/network I/O.
        """
        count = self.server.request_count
        with self.assertRaises(MatrixOnboardingError) as raised:
            await self.complete(resume=True, migrate_tofu=True, trust_mode="sas")

        self.assertEqual(raised.exception.reason, "transition")
        self.assertFalse(self.credentials.exists())
        self.assertFalse(self.credentials.with_name(".credentials.json.onboarding.lock").exists())
        self.assertEqual(self.server.request_count, count)

    async def test_preserves_baseline_when_v2_redundant_migration_omits_mode(self) -> None:
        """Given committed v2 ready; When a redundant conversion flag is supplied; Then reuse it."""
        ready = await self.complete(trust_mode="tofu")
        with open_matrix_state(ready.connection(), self.crypto) as state:
            baseline = read_room_tofu(state.attach_store(), ready.room_id)
            identity = state.identity
        inode = (self.crypto / "crypto.db").stat().st_ino

        repeated = await self.complete(resume=True, migrate_tofu=True, trust_mode=None)

        self.assertEqual(repeated, ready)
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            self.assertEqual(read_room_tofu(state.attach_store(), ready.room_id), baseline)
            self.assertEqual(state.identity, identity)
        self.assert_passive()
