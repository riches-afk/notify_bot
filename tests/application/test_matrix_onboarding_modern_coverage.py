import asyncio
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationDevice
from relay_engine.infrastructure.matrix_onboarding_sas_driver import MatrixSasDriver
from relay_engine.infrastructure.matrix_onboarding_sas_resources import onboarding_sas_session
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
    VerificationPrompts,
)
from tests.manual.matrix_onboarding_nio import matrix_peer


class MatrixOnboardingModernCoverageTests(MatrixOnboardingVerificationFixture):
    async def test_covers_joined_devices_when_bot_responds_to_every_native_start(self) -> None:
        """Given siblings and ID collisions; When peers Start; Then cover all eligible devices."""
        await self.add_peer("sender", "SECOND")
        await self.add_peer("another", "PEER")
        await self.add_peer("third", "ENGINE")
        deleted = await self.add_peer("receiver", "DELETED")
        departed = await self.add_peer("departed", "PEER")
        excluded = {(deleted.client.user_id, deleted.client.device_id),
                    (departed.client.user_id, departed.client.device_id)}
        self.server.hidden_devices.add((deleted.client.user_id, deleted.client.device_id))
        self.server.members[departed.client.user_id] = "leave"
        expected = set(self.peers) - excluded
        self.peer_starts = True
        prepare, pump = VerificationPrompts.prepare_device, MatrixSasDriver._pump

        async def preparing(prompts: VerificationPrompts, device: MatrixVerificationDevice) -> None:
            self.peer_start_sent.clear()
            prompts.release.clear()
            await prepare(prompts, device)

        async def batch(driver: MatrixSasDriver) -> None:
            await self.peer_start_sent.wait()
            await pump(driver)

        with (
            patch.object(VerificationPrompts, "prepare_device", preparing),
            patch.object(MatrixSasDriver, "_pump", batch),
        ):
            task = self.start_verification()
            async with asyncio.timeout(10):
                for count in range(1, len(expected) + 1):
                    challenge = await self.prompts.comparisons.get()
                    recipients = self.request_recipients()
                    self.assertEqual(len(recipients), count)
                    self.assertEqual(recipients[-1],
                                     (challenge.device.user_id, challenge.device.device_id))
                    self.prompts.release.set()
                report = await task

        self.assertCountEqual(self.request_recipients(), expected)
        self.assertCountEqual([(device.user_id, device.device_id)
                               for device in self.prompts.prepared], expected)
        self.assertCountEqual([(device.user_id, device.device_id) for device in report.devices],
                              expected)
        self.assertEqual(report.room_id, self.server.room_id)
        local = self.sender.user_id, self.sender.device_id
        sent = [record for record in self.server.verification_records if record.sender == local]
        self.assertEqual([record.event_type for record in sent], [
            "m.key.verification.request", "m.key.verification.accept", "m.key.verification.key",
            "m.key.verification.mac", "m.key.verification.done",
        ] * len(expected))
        self.assertEqual(len({request.transaction_id for request in self.requests}), len(expected))
        self.assertNotIn(local, self.request_recipients())
        for device in report.devices:
            peer = self.peers[(device.user_id, device.device_id)]
            self.assertEqual((device.ed25519, device.curve25519),
                             (peer.identity_keys["ed25519"], peer.identity_keys["curve25519"]))
            self.assertEqual((device.pin, device.sdk_trust, device.authorized),
                             ("active", "verified", True))
            self.assert_trusted(device.user_id, device.device_id)
        self.assertFalse((self.root / "inbox.db").exists())
        self.assert_passive()

    async def test_rejects_new_native_flow_when_signed_keys_rotate_during_ready_wait(self) -> None:
        """Given a held Ready; When real peer keys rotate; Then no new proof, prompt or trust."""
        self.ready_release.clear()
        user, device_id = next(iter(self.peers))
        peer = self.peers[(user, device_id)]
        identity = next(item for item in self.server.identities.values()
                        if (item.user_id, item.device_id) == (user, device_id))
        inodes = self.crypto.stat().st_ino, (self.crypto / "crypto.db").stat().st_ino
        async with onboarding_sas_session(self.settings, self.server.room_id) as session:
            report, = await session.coverage()
            engine = session.state.identity
            candidate = MatrixVerificationDevice(user, device_id, report.ed25519, report.curve25519)
            task = asyncio.create_task(session.driver.verify(candidate, self.prompts))
            try:
                async with asyncio.timeout(5):
                    await self.request_received.wait()
                    flow = session.client.flow
                    assert flow is not None
                    self.assertFalse(flow.ready.is_set())
                    self.assertEqual(session.client.key_verifications, {})
                    self.assertEqual(session.client._issuer()._transactions, {})
                    self.server.one_time_keys[(user, device_id)] = {}
                    async with matrix_peer(
                        self.server, identity, self.root / "replacement",
                    ) as rotated:
                        self.assertNotEqual(rotated.identity_keys, peer.identity_keys)

                        self.ready_release.set()
                        with self.assertRaises(MatrixSessionError):
                            await task

                    self.assertTrue(flow.ready.is_set())
                    self.assertIsNone(flow.selected)
                    self.assertEqual(session.client.key_verifications, {})
                    self.assertEqual(session.client._issuer()._transactions, {})
                    self.assertEqual(self.prompts.challenges, [])
                    self.assertIsNone(session.state.attach_store().read_pin(user, device_id))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        with open_matrix_state(self.settings.connection, self.crypto) as state:
            self.assertEqual(state.identity, engine)
        self.assertEqual((self.crypto.stat().st_ino,
                          (self.crypto / "crypto.db").stat().st_ino), inodes)
        self.assertEqual((self.server.login_attempt_count, self.server.login_count), (0, 0))
        self.assertEqual(len(self.server.identities), 2)
        self.assertEqual(self.request_recipients(), [(user, device_id)])
        self.assert_trusted(user, device_id, expected=False)
        self.assertFalse((self.root / "inbox.db").exists())
        self.assert_passive()
