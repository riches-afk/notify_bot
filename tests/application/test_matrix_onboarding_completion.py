import asyncio

from relay_engine.domain.matrix_onboarding import (
    MatrixOnboardingError,
    MatrixReady,
    MatrixVerifying,
)
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.infrastructure.matrix_onboarding_files import (
    open_matrix_onboarding,
    read_matrix_credentials,
)
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture


class MatrixOnboardingCompletionTests(MatrixOnboardingCompletionFixture):
    async def test_publishes_retained_identity_when_native_verification_finishes(self) -> None:
        """Given a real account and peer; When fully onboarding; Then only ready is consumable."""
        result = await self.complete()

        self.assertIsInstance(result, MatrixReady)
        self.assertEqual(read_matrix_credentials(self.credentials), result)
        self.assertEqual(self.completion_prompts.sender, (result.user_id, result.device_id))
        self.assertEqual(self.server.login_count, 1)
        self.assert_passive()

    async def test_keeps_verifying_and_lock_when_comparison_and_peer_mac_are_pending(self) -> None:
        """Given a gated peer; When local confirms; Then ready waits for real peer MAC."""
        peer = next(iter(self.peers.values()))
        peer.confirm_release.clear()
        self.completion_prompts.release.clear()
        task = asyncio.create_task(self.complete())
        try:
            async with asyncio.timeout(10):
                await self.completion_prompts.displayed.wait()
            retained = self.state()
            self.assertIsInstance(retained, MatrixVerifying)
            with self.assertRaises(MatrixOnboardingError):
                read_matrix_credentials(self.credentials)
            with (self.assertRaises(MatrixOnboardingError) as locked,
                  open_matrix_onboarding(self.credentials, self.crypto)):
                self.fail("Credential lock must remain owned")
            self.assertEqual(locked.exception.reason, "locked")
            self.completion_prompts.release.set()
            async with asyncio.timeout(5):
                await peer.local_mac_received.wait()
            self.assertFalse(peer.confirmed.is_set())
            self.assertFalse(task.done())
            self.assertIsInstance(self.state(), MatrixVerifying)
            peer.confirm_release.set()
            result = await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(read_matrix_credentials(self.credentials), result)
        self.assertEqual(retained.model_dump(exclude={"phase"}),
                         result.model_dump(exclude={"phase"}))
        self.assert_passive()

    async def test_retains_nonready_when_operator_rejects_native_emoji(self) -> None:
        """Given a native challenge; When rejected; Then no ready credential is published."""
        self.completion_prompts.decision = "reject"

        with self.assertRaises(MatrixVerificationError):
            await self.complete()

        self.assertIsInstance(self.state(), MatrixVerifying)
        with self.assertRaises(MatrixOnboardingError):
            read_matrix_credentials(self.credentials)
        self.assert_passive()

    async def test_revalidates_without_login_when_ready_is_explicitly_resumed(self) -> None:
        """Given ready credentials; When resumed; Then fresh trust uses the exact same identity."""
        original = await self.complete()
        self.completion_prompts.prepared.clear()
        self.completion_prompts.calls.clear()
        before = tuple(self.server.verification_records)
        self.assertEqual(
            [record.recipient for record in before
             if record.sender == (original.user_id, original.device_id)
             and record.event_type == "m.key.verification.start"],
            list(self.peers),
        )

        repeated = await self.complete(resume=True)

        self.assertEqual(repeated, original)
        self.assertEqual(self.server.login_count, 1)
        self.assertEqual(self.completion_prompts.prepared, [])
        self.assertEqual(self.completion_prompts.calls, [])
        self.assertEqual(tuple(self.server.verification_records), before)
        self.assert_passive()
