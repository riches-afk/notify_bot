from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)


class MatrixOnboardingVerificationTests(MatrixOnboardingVerificationFixture):
    async def test_commits_dual_trust_when_local_confirmation_precedes_peer_mac(self) -> None:
        """Given real loopback peers; When local confirms first; Then fresh coverage is trusted."""
        self.prompts.local_first = True

        report = await self.verify()

        self.assertEqual(len(report.devices), 1)
        self.assertTrue(all(device.authorized for device in report.devices))
        self.assertEqual(self.confirmation_order, [False])
        device = self.prompts.prepared[0]
        self.assert_trusted(device.user_id, device.device_id)
        self.assert_passive()

    async def test_commits_dual_trust_when_peer_mac_precedes_local_confirmation(self) -> None:
        """Given real loopback peers; When peer confirms first; Then trust survives reopen."""
        self.prompts.local_first = False

        report = await self.verify()

        self.assertEqual(len(report.devices), 1)
        self.assertEqual(self.confirmation_order, [True])
        device = self.prompts.prepared[0]
        self.assert_trusted(device.user_id, device.device_id)
        self.assert_passive()

    async def test_skips_comparison_when_same_store_is_freshly_trusted_on_repeat(self) -> None:
        """Given a completed verification; When repeating against fresh keys; Then reuse trust."""
        await self.verify()
        self.prompts.challenges.clear()
        self.prompts.prepared.clear()
        before = tuple(self.server.verification_records)
        self.assertEqual(self.request_recipients(), list(self.peers))

        report = await self.verify()

        self.assertEqual(len(report.devices), 1)
        self.assertTrue(report.devices[0].authorized)
        self.assertEqual(self.prompts.prepared, [])
        self.assertEqual(self.prompts.challenges, [])
        self.assertEqual(tuple(self.server.verification_records), before)
        self.assert_passive()
