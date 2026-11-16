import asyncio
from time import time

from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationDevice
from relay_engine.infrastructure.matrix_onboarding_sas_resources import onboarding_sas_session
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)


class MatrixOnboardingModernHandshakeTests(MatrixOnboardingVerificationFixture):
    async def test_waits_without_native_sas_when_request_has_no_ready(self) -> None:
        """Given an idle peer; When Request arrives; Then native creation waits for Ready."""
        self.ready_release.clear()
        async with onboarding_sas_session(self.settings, self.server.room_id) as session:
            await session.coverage()
            peer = next(iter(self.peers.values()))
            device = MatrixVerificationDevice(peer.client.user_id, peer.client.device_id,
                                              peer.identity_keys["ed25519"],
                                              peer.identity_keys["curve25519"])
            task = asyncio.create_task(session.driver.verify(device, self.prompts))
            try:
                async with asyncio.timeout(2):
                    await self.request_received.wait()
                self.assertEqual(session.client.key_verifications, {})
                self.assertEqual(session.client._issuer()._transactions, {})
                self.assertEqual(self.prompts.challenges, [])
                records = list(self.server.verification_records)
                self.assertEqual(records[0].event_type, "m.key.verification.request")
                self.assertEqual(records[0].recipient, (device.user_id, device.device_id))
                self.ready_release.set()
                await task
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(self.peer_verified.is_set())

    async def test_finishes_modern_exchange_when_native_initiator_is_bot(self) -> None:
        """Given native peers; When both affirm; Then Request/SAS/Done yields fresh coverage."""
        before = int(time() * 1000)

        report = await self.verify()
        async with asyncio.timeout(2):
            await self.peer_done_received.wait()

        local = self.sender.user_id, self.sender.device_id
        sent = [record for record in self.server.verification_records if record.sender == local]
        self.assertEqual(sent[0].event_type, "m.key.verification.request")
        self.assertEqual(sent[-1].event_type, "m.key.verification.done")
        self.assertEqual(len({record.transaction_id for record in sent}), 1)
        self.assertTrue(all(device.authorized for device in report.devices))
        peer = next(iter(self.peers.values()))
        self.assertTrue(peer.client.key_verifications[sent[0].transaction_id].verified)
        self.assertGreaterEqual(self.requests[0].timestamp, before)
        self.assertLessEqual(self.requests[0].timestamp, int(time() * 1000))
        self.assert_passive()
