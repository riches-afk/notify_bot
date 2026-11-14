import asyncio

from relay_engine.domain.matrix_errors import MatrixSessionError
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)


class MatrixOnboardingVerificationLifecycleTests(MatrixOnboardingVerificationFixture):
    async def test_keeps_sync_active_when_peer_mac_is_pending(self) -> None:
        """Given local confirmation; When peer confirmation waits; Then sync stays active."""
        self.peer_mac_release.clear()
        task = self.start_verification()
        async with asyncio.timeout(10):
            await self.peer_mac_pending.wait()
            count = self.server.sync_count
            self.server.sync_entered.clear()

            await self.server.sync_entered.wait()

            self.assertGreater(self.server.sync_count, count)
            self.assertFalse(task.done())
            self.peer_mac_release.set()
            report = await task
        self.assertTrue(report.devices[0].authorized)
        self.assert_passive()

    async def test_preserves_committed_device_when_later_prompt_is_interrupted(self) -> None:
        """Given one committed device; When the next prompt is interrupted; Then resume the rest."""
        await self.add_peer("receiver", "SECOND")

        async def hold_second() -> None:
            self.prompts.release.clear()
        self.prompts.after_compare = hold_second
        task = self.start_verification()
        async with asyncio.timeout(10):
            first = await self.prompts.comparisons.get()
            second = await self.prompts.comparisons.get()

            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assert_trusted(first.device.user_id, first.device.device_id)
        self.assert_trusted(second.device.user_id, second.device.device_id, False)
        await self.drain_remotes()
        self.prompts.release.set()
        self.prompts.after_compare = None
        self.prompts.prepared.clear()
        report = await self.verify()
        self.assertEqual(len(report.devices), 2)
        self.assertEqual([device.device_id for device in self.prompts.prepared], ["SECOND"])
        self.assertTrue(all(device.authorized for device in report.devices))
        self.assert_passive()

    async def test_rejects_start_when_another_device_of_intended_account_initiates(self) -> None:
        """Given an intended peer; When its sibling initiates instead; Then authorize neither."""
        await self.add_peer("receiver", "SECOND")
        user, _ = next(iter(self.peers))
        self.prompts.initiator = (user, "SECOND")

        with self.assertRaises(MatrixSessionError):
            await self.verify()

        self.assert_trusted(user, "PEER", False)
        self.assert_trusted(user, "SECOND", False)
        self.assert_passive()

    async def test_rejects_start_when_same_device_string_belongs_to_another_user(self) -> None:
        """Given colliding device IDs; When the wrong user initiates; Then authorize neither."""
        original = next(iter(self.peers))
        await self.add_peer("another", "PEER")
        self.prompts.initiator = original

        with self.assertRaises(MatrixSessionError):
            await self.verify()

        for user, device in self.peers:
            self.assert_trusted(user, device, False)
        self.assert_passive()
