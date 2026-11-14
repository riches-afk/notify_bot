from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_operations import MatrixDeviceReport
from relay_engine.infrastructure.matrix_onboarding_sas_resources import MatrixSasSession
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)
from tests.manual.matrix_onboarding_nio import matrix_peer


class MatrixOnboardingVerificationRefreshTests(MatrixOnboardingVerificationFixture):
    async def test_adds_new_member_when_final_authorized_observation_is_raced(self) -> None:
        """Given authorized coverage; When a new member appears; Then final refresh verifies it."""
        native = MatrixSasSession.coverage
        added = False

        async def coverage(session: MatrixSasSession) -> tuple[MatrixDeviceReport, ...]:
            nonlocal added
            reports = await native(session)
            if all(report.authorized for report in reports) and not added:
                added = True
                await self.add_peer("newmember", "NEW")
            return reports

        with patch.object(MatrixSasSession, "coverage", coverage):
            report = await self.verify()

        self.assertEqual(len(report.devices), 2)
        self.assertEqual(len(self.prompts.challenges), 2)
        self.assertTrue(all(device.authorized for device in report.devices))
        self.assert_passive()

    async def test_fails_closed_when_signed_keys_change_during_final_refresh(self) -> None:
        """Given committed native SAS trust; When final keys change; Then return no success."""
        pair = next(iter(self.peers))
        identity = next(item for item in self.server.identities.values()
                        if (item.user_id, item.device_id) == pair)
        original = self.server.device_keys[pair]
        self.server.one_time_keys[pair] = {}
        async with matrix_peer(self.server, identity, self.root / "replacement"):
            replacement = self.server.device_keys[pair]
        self.server.device_keys[pair] = original
        native = MatrixSasSession.coverage
        changed = False

        async def coverage(session: MatrixSasSession) -> tuple[MatrixDeviceReport, ...]:
            nonlocal changed
            reports = await native(session)
            if all(report.authorized for report in reports) and not changed:
                changed = True
                self.server.device_keys[pair] = replacement
            return reports

        with (patch.object(MatrixSasSession, "coverage", coverage),
              self.assertRaises(MatrixSessionError)):
            await self.verify()

        self.assertTrue(changed)
        self.assert_trusted(*pair)
        self.assert_passive()

    async def test_rejects_stale_deleted_cache_when_signed_device_reappears(self) -> None:
        """Given a formerly deleted device; When it reappears; Then never silently omit it."""
        await self.add_peer("receiver", "SECOND")
        await self.verify()
        pair = next(iter(self.peers))
        self.server.hidden_devices.add(pair)
        await self.verify()
        self.server.hidden_devices.remove(pair)

        with self.assertRaises(MatrixSessionError):
            await self.verify()

        self.assert_trusted(*pair)
