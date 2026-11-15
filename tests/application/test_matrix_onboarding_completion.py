import asyncio
from unittest.mock import patch

from relay_engine.domain.matrix_onboarding import (
    MatrixOnboardingError,
    MatrixReady,
    MatrixVerifying,
)
from relay_engine.infrastructure.matrix_onboarding_files import (
    open_matrix_onboarding,
    read_matrix_credentials,
)
from relay_engine.infrastructure.matrix_onboarding_tofu import MatrixTofuSession
from relay_engine.infrastructure.matrix_room_tofu import RoomTofuBaseline, read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture


class MatrixOnboardingCompletionTests(MatrixOnboardingCompletionFixture):
    async def test_publishes_retained_identity_when_tofu_validation_finishes(self) -> None:
        """Given a real account and peer; When fully onboarding; Then only ready is consumable."""
        result = await self.complete()

        self.assertIsInstance(result, MatrixReady)
        self.assertEqual(read_matrix_credentials(self.credentials), result)
        self.assertEqual(self.completion_prompts.sender, (result.user_id, result.device_id))
        self.assertEqual(self.server.login_count, 1)
        self.assertEqual(result.schema_version, 2)
        self.assert_passive()

    async def test_keeps_verifying_and_lock_when_final_observation_is_pending(self) -> None:
        """Given committed trust; When final observation waits; Then ready and unlock wait."""
        entered, release = asyncio.Event(), asyncio.Event()
        original = MatrixTofuSession.coverage

        async def coverage(session: MatrixTofuSession, *, initialize: bool = False
                           ) -> RoomTofuBaseline:
            if not initialize:
                entered.set()
                await release.wait()
            return await original(session, initialize=initialize)

        with patch.object(MatrixTofuSession, "coverage", coverage):
            task = asyncio.create_task(self.complete())
            try:
                async with asyncio.timeout(3):
                    await entered.wait()
                retained = self.state()
                self.assertIsInstance(retained, MatrixVerifying)
                with self.assertRaises(MatrixOnboardingError):
                    read_matrix_credentials(self.credentials)
                with (self.assertRaises(MatrixOnboardingError) as locked,
                      open_matrix_onboarding(self.credentials, self.crypto)):
                    self.fail("Credential lock must remain owned")
                self.assertEqual(locked.exception.reason, "locked")
                self.assertFalse(task.done())
                release.set()
                result = await task
            finally:
                release.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(read_matrix_credentials(self.credentials), result)
        self.assertEqual(retained.model_dump(exclude={"phase"}),
                         result.model_dump(exclude={"phase"}))
        self.assert_passive()

    async def test_includes_siblings_when_only_exact_sender_is_excluded(self) -> None:
        """Given a sender sibling; When onboarding without peer input; Then freeze both peers."""
        await self.add_peer("sender", "SIBLING")

        ready = await self.complete()

        with open_matrix_state(ready.connection(), self.crypto) as state:
            store = state.attach_store()
            baseline = read_room_tofu(store, ready.room_id)
            assert baseline is not None
            self.assertEqual({(device.user_id, device.device_id) for device in baseline.devices},
                             set(self.peers))
            self.assertIsNone(store.read_pin(ready.user_id, ready.device_id))
            for pair in self.peers:
                cached = store.load_device_keys()[pair[0]][pair[1]]
                self.assertTrue(cached.verified and store.is_device_verified(cached))
        self.assert_passive()

    async def test_revalidates_without_login_when_ready_is_explicitly_resumed(self) -> None:
        """Given ready credentials; When resumed; Then fresh trust uses the exact same identity."""
        original = await self.complete()
        self.completion_prompts.prepared.clear()
        self.completion_prompts.calls.clear()
        before = tuple(self.server.verification_records)
        self.assertEqual(before, ())

        repeated = await self.complete(resume=True)

        self.assertEqual(repeated, original)
        self.assertEqual(self.server.login_count, 1)
        self.assertEqual(self.completion_prompts.prepared, [])
        self.assertEqual(self.completion_prompts.calls, [])
        self.assertEqual(tuple(self.server.verification_records), before)
        self.assert_passive()
