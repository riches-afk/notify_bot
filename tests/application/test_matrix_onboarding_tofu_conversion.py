import asyncio
from typing import Literal

from relay_engine.domain.matrix_onboarding import MatrixAuthenticated, MatrixReady
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.matrix_room_tofu import read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture


class MatrixOnboardingTofuConversionTests(MatrixOnboardingCompletionFixture):
    async def convert(self, phase: Literal["provisioning", "ready"]) -> None:
        retained = await self.login()
        legacy = retained.model_dump()
        legacy.update(schema_version=1, phase=phase)
        if phase == "ready":
            ready = MatrixReady.model_validate(legacy)
            self.credentials.write_text(ready.model_dump_json())
            self.assertEqual(read_matrix_credentials(self.credentials), ready)
        else:
            self.credentials.write_text(retained.model_dump_json().replace(
                '"schema_version":2', '"schema_version":1',
            ))
        inode = (self.crypto / "crypto.db").stat().st_ino
        with open_matrix_state(retained.connection(), self.crypto) as state:
            identity = state.identity

        result = await self.complete(resume=True, migrate_tofu=True)

        self.assertEqual(result.schema_version, 2)
        self.assertEqual(result.connection(), retained.connection())
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        with open_matrix_state(result.connection(), self.crypto) as state:
            self.assertEqual(state.identity, identity)
            self.assertIsNotNone(read_room_tofu(state.attach_store(), result.room_id))
        self.assertEqual(self.server.login_count, 1)

    async def test_converts_provisioning_when_legacy_login_is_retained(self) -> None:
        """Given v1 provisioning; When explicitly converting; Then keep the exact crypto store."""
        await self.convert("provisioning")

    async def test_withdraws_legacy_ready_when_explicit_conversion_begins(self) -> None:
        """Given consumable v1 ready; When converting; Then establish a roster without relogin."""
        await self.convert("ready")

    async def test_reuses_authentication_when_conversion_precedes_crypto_creation(self) -> None:
        """Given v1 login before room input; When explicitly converting; Then reuse that login."""
        self.completion_prompts.room_release.clear()
        task = asyncio.create_task(self.complete())
        try:
            async with asyncio.timeout(3):
                await self.completion_prompts.room_entered.wait()
            retained = self.state()
            assert isinstance(retained, MatrixAuthenticated)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(self.crypto.exists())
        self.credentials.write_text(retained.model_dump_json().replace(
            '"schema_version":2', '"schema_version":1',
        ))
        self.completion_prompts.room_release.set()
        self.completion_prompts.calls.clear()

        ready = await self.complete(resume=True, migrate_tofu=True)

        self.assertEqual(ready.connection(), retained.connection())
        self.assertEqual(self.completion_prompts.calls, ["room_id"])
        self.assertEqual(self.server.login_count, 1)
        self.assert_passive()
