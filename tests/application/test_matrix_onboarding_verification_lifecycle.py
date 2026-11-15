import asyncio
from datetime import timedelta
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixVerificationDevice,
    MatrixVerificationError,
)
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_sas_api import ToDeviceMessage
from relay_engine.infrastructure.matrix_sas_client import OnboardingSasClient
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
        before_starts = len(self.start_recipients())
        report = await self.verify()
        self.assertEqual(len(report.devices), 2)
        self.assertEqual([device.device_id for device in self.prompts.prepared], ["SECOND"])
        self.assertTrue(all(device.authorized for device in report.devices))
        self.assertEqual(self.start_recipients()[before_starts:],
                         [(self.server.account("receiver").user_id, "SECOND")])
        self.assert_passive()

    async def test_keeps_untrusted_when_native_age_or_inactivity_expires(self) -> None:
        """Given a silent peer; When native SAS age or inactivity expires; Then no trust commits."""
        initiate = OnboardingSasClient.initiate_sas

        async def prepare(device: MatrixVerificationDevice) -> None:
            self.prompts.prepared.append(device)

        for inactivity in (False, True):
            with self.subTest(inactivity=inactivity):
                async def expire(
                    client: OnboardingSasClient, peer: VerifiedMatrixDevice,
                    *, inactivity: bool = inactivity,
                ) -> ToDeviceMessage:
                    start = await initiate(client, peer)
                    transaction = start.content["transaction_id"]
                    assert isinstance(transaction, str)
                    sas = client.key_verifications[transaction]
                    if inactivity:
                        sas._last_event_time -= timedelta(minutes=2)
                    else:
                        sas.creation_time -= timedelta(minutes=6)
                    return start

                before_starts = len(self.start_recipients())
                with (
                    patch.object(self.prompts, "prepare_device", prepare),
                    patch.object(OnboardingSasClient, "initiate_sas", expire),
                    self.assertRaises(MatrixVerificationError) as raised,
                ):
                    await self.verify()

                self.assertEqual(raised.exception.reason, "timeout")
                self.assertEqual(raised.exception.phase, "accept")
                self.assertEqual(raised.exception.origin, "local")
                self.assertEqual(raised.exception.cancel_code, "m.timeout")
                self.assertEqual(self.start_recipients()[before_starts:], list(self.peers))
                self.assertEqual(self.server.verification_records[-1].event_type,
                                 "m.key.verification.cancel")
                self.assertEqual(self.prompts.challenges, [])
                for user, device in self.peers:
                    self.assert_trusted(user, device, False)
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
