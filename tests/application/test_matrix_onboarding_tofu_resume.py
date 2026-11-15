import asyncio
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import (
    MatrixOnboardingError,
    MatrixProvisioning,
    MatrixReady,
    MatrixVerifying,
)
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding
from relay_engine.infrastructure.matrix_room_tofu import (
    RoomTofuBaseline,
    initialize_room_tofu,
    read_room_tofu,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store import GuardedMatrixStore
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture


class MatrixOnboardingTofuResumeTests(MatrixOnboardingCompletionFixture):
    async def test_initializes_once_when_interrupted_before_baseline_commit(self) -> None:
        """Given precommit cancellation; When resuming; Then retain identity and initialize once."""
        with (patch("relay_engine.infrastructure.matrix_onboarding_tofu.initialize_room_tofu",
                    side_effect=asyncio.CancelledError), self.assertRaises(asyncio.CancelledError)):
            await self.complete()
        retained = self.state()
        assert isinstance(retained, MatrixProvisioning) and retained.room_id is not None
        with open_matrix_state(retained.connection(), self.crypto) as state:
            identity = state.identity
            self.assertIsNone(read_room_tofu(state.attach_store(), retained.room_id))

        ready = await self.complete(resume=True)

        self.assertEqual(ready.connection(), retained.connection())
        self.assertEqual(self.server.login_count, 1)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            self.assertEqual(state.identity, identity)
            self.assertIsNotNone(read_room_tofu(state.attach_store(), ready.room_id))
        self.assert_passive()

    async def test_compares_existing_row_when_commit_precedes_checkpoint_interruption(self) -> None:
        """Given commit before JSON advance; When resuming; Then never initialize again."""
        def commit(store: GuardedMatrixStore, baseline: RoomTofuBaseline) -> None:
            self.assertIsInstance(self.state(), MatrixProvisioning)
            initialize_room_tofu(store, baseline)
            raise asyncio.CancelledError

        with (patch("relay_engine.infrastructure.matrix_onboarding_tofu.initialize_room_tofu",
                    commit),
              self.assertRaises(asyncio.CancelledError)):
            await self.complete()
        retained = self.state()
        assert isinstance(retained, MatrixProvisioning) and retained.room_id is not None
        inode = (self.crypto / "crypto.db").stat().st_ino
        with open_matrix_state(retained.connection(), self.crypto) as state:
            identity = state.identity
            baseline = read_room_tofu(state.attach_store(), retained.room_id)
            self.assertIsNotNone(baseline)

        with patch("relay_engine.infrastructure.matrix_onboarding_tofu.initialize_room_tofu",
                   side_effect=AssertionError("Committed baseline cannot be initialized again")):
            ready = await self.complete(resume=True, migrate_tofu=True)

        self.assertEqual(ready.connection(), retained.connection())
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            self.assertEqual(state.identity, identity)
            self.assertEqual(read_room_tofu(state.attach_store(), ready.room_id), baseline)
        self.assertEqual(self.server.login_count, 1)

    async def test_refuses_relearning_when_v2_verifying_or_ready_has_no_baseline(self) -> None:
        """Given missing committed trust; When resuming even with migration; Then fail closed."""
        provisioning = await self.login()
        verifying = MatrixVerifying.model_validate({
            **provisioning.model_dump(), "phase": "verifying",
        })
        with open_matrix_onboarding(self.credentials, self.crypto) as files:
            files.write(verifying)
        for phase in ("verifying", "ready"):
            if phase == "ready":
                with open_matrix_onboarding(self.credentials, self.crypto) as files:
                    files.write(MatrixReady.model_validate({
                        **verifying.model_dump(), "phase": "ready",
                    }))
            with (self.subTest(phase=phase),
                  patch("relay_engine.infrastructure.matrix_onboarding_tofu.initialize_room_tofu",
                        side_effect=AssertionError("Must not relearn missing v2 trust")),
                  self.assertRaises(MatrixSessionError) as raised):
                await self.complete(resume=True, migrate_tofu=True)
            self.assertEqual(raised.exception.category, "permanent")
            self.assertEqual(self.state(), verifying)

    async def test_refuses_new_member_when_committed_provisioning_is_resumed(self) -> None:
        """Given commit before checkpoint; When the roster changes; Then migration cannot reset."""
        def commit(store: GuardedMatrixStore, baseline: RoomTofuBaseline) -> None:
            initialize_room_tofu(store, baseline)
            raise asyncio.CancelledError

        with (patch("relay_engine.infrastructure.matrix_onboarding_tofu.initialize_room_tofu",
                    commit), self.assertRaises(asyncio.CancelledError)):
            await self.complete()
        retained = self.state()
        await self.add_peer("newmember", "NEW")

        with (patch("relay_engine.infrastructure.matrix_onboarding_tofu.initialize_room_tofu",
                    side_effect=AssertionError("Existing room trust cannot be reset")),
              self.assertRaises(MatrixSessionError) as raised):
            await self.complete(resume=True, migrate_tofu=True)

        self.assertEqual(raised.exception.category, "permanent")
        self.assertEqual(self.state(), retained)

    async def test_converts_legacy_verifying_when_operator_explicitly_migrates(self) -> None:
        """Given v1 verified keys without roster; When converting; Then retain the same store."""
        provisioning = await self.login()
        legacy = MatrixVerifying.model_validate({
            **provisioning.model_dump(), "schema_version": 1, "phase": "verifying",
        })
        self.credentials.write_text(legacy.model_dump_json())
        with open_matrix_state(legacy.connection(), self.crypto) as state:
            identity = state.identity
        inode = (self.crypto / "crypto.db").stat().st_ino

        ready = await self.complete(resume=True, migrate_tofu=True)

        self.assertEqual(ready.schema_version, 2)
        self.assertEqual(ready.connection(), legacy.connection())
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            self.assertEqual(state.identity, identity)
            self.assertIsNotNone(read_room_tofu(state.attach_store(), ready.room_id))
        self.assertEqual(self.server.login_count, 1)
        self.assert_passive()

    async def test_rejects_conversion_when_resume_is_not_requested(self) -> None:
        """Given no identity; When migration lacks resume; Then create no credentials or lock."""
        with self.assertRaises(MatrixOnboardingError):
            await self.complete(migrate_tofu=True)

        self.assertFalse(self.credentials.exists())
        self.assertFalse(self.credentials.with_name(".credentials.json.onboarding.lock").exists())
        self.assertEqual(self.server.login_count, 0)
