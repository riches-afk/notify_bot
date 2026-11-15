import asyncio

from relay_engine.domain.matrix_errors import MatrixSessionError
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)
from tests.manual.matrix_onboarding_nio import matrix_peer


class MatrixOnboardingVerificationCoverageTests(MatrixOnboardingVerificationFixture):
    async def test_covers_account_peers_when_only_exact_sender_is_excluded(self) -> None:
        """Given own and foreign peers; When verifying room coverage; Then include own peers."""
        await self.add_peer("sender", "SECOND")
        await self.add_peer("another", "PEER")
        expected = set(self.peers)
        self.prompts.release.clear()
        task = self.start_verification()

        try:
            async with asyncio.timeout(10):
                await self.prompts.displayed.wait()
                recipients = self.request_recipients()
                self.assertEqual(len(recipients), 1)
                self.assertIn(recipients[0], expected)
                self.prompts.release.set()
                report = await task
        finally:
            self.prompts.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.assertCountEqual(self.request_recipients(), expected)
        self.assertEqual({(device.user_id, device.device_id)
                          for device in report.devices}, expected)
        self.assertEqual({(device.user_id, device.device_id)
                          for device in self.prompts.prepared}, expected)
        for user, device in expected:
            self.assert_trusted(user, device)
        self.assert_passive()

    async def test_distinguishes_users_when_device_strings_collide(self) -> None:
        """Given device-string collisions; When verifying; Then correlate exact identity pairs."""
        await self.add_peer("another", "PEER")
        await self.add_peer("third", "ENGINE")

        report = await self.verify()

        self.assertEqual(len(report.devices), 3)
        self.assertEqual(len(self.prompts.challenges), 3)
        self.assertCountEqual(self.request_recipients(), self.peers)
        self.assertEqual({(device.user_id, device.device_id) for device in report.devices},
                         set(self.peers))
        self.assert_passive()

    async def test_verifies_new_device_when_final_coverage_adds_candidate(self) -> None:
        """Given one comparison; When a signed device appears; Then verify it before return."""
        async def add_device() -> None:
            self.prompts.after_compare = None
            await self.add_peer("receiver", "NEW")
        self.prompts.after_compare = add_device

        report = await self.verify()

        self.assertEqual(len(report.devices), 2)
        self.assertEqual(len(self.prompts.challenges), 2)
        self.assertTrue(all(device.authorized for device in report.devices))
        self.assertCountEqual(self.request_recipients(), self.peers)

    async def test_excludes_deleted_device_when_final_coverage_removes_it(self) -> None:
        """Given signed peers; When an unverified peer disappears; Then exclude deletion."""
        await self.add_peer("receiver", "SECOND")
        deleted = (next(iter(self.peers))[0], "SECOND")

        async def delete_device() -> None:
            self.server.hidden_devices.add(deleted)
        self.prompts.after_compare = delete_device

        report = await self.verify()

        self.assertEqual(len(report.devices), 1)
        self.assertNotIn(deleted, {(device.user_id, device.device_id) for device in report.devices})
        self.assertEqual(len(self.prompts.challenges), 1)
        self.assertEqual(self.request_recipients(), [(next(iter(self.peers))[0], "PEER")])
        self.assert_trusted(*deleted, expected=False)

    async def test_fails_closed_when_active_signed_keys_change_on_repeat(self) -> None:
        """Given verified keys; When real SDK keys change; Then reject stale authorization."""
        await self.verify()
        user, device = next(iter(self.peers))
        identity = next(identity for identity in self.server.identities.values()
                        if (identity.user_id, identity.device_id) == (user, device))
        self.server.one_time_keys[(user, device)] = {}
        async with matrix_peer(self.server, identity, self.root / "replacement"):

            with self.assertRaises(MatrixSessionError):
                await self.verify()

        self.assertEqual(len(self.prompts.challenges), 1)
        self.assert_trusted(user, device)
