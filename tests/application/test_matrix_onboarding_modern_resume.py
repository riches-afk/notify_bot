import asyncio
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixVerificationDevice,
    MatrixVerificationError,
)
from relay_engine.infrastructure.matrix_onboarding_control import (
    MatrixVerificationDone,
    MatrixVerificationReady,
)
from relay_engine.infrastructure.matrix_onboarding_sas_driver import MatrixSasDriver
from relay_engine.infrastructure.matrix_onboarding_sas_resources import onboarding_sas_session
from relay_engine.infrastructure.matrix_sas_api import ToDeviceMessage
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_store import LocalIdentity
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)
from tests.manual.matrix_onboarding_nio import matrix_peer


class MatrixOnboardingModernResumeTests(MatrixOnboardingVerificationFixture):
    def engine_binding(self) -> tuple[LocalIdentity, int, int]:
        with open_matrix_state(self.settings.connection, self.crypto) as state:
            return (state.identity, self.crypto.stat().st_ino,
                    (self.crypto / "crypto.db").stat().st_ino)

    def assert_retained_engine(self, before: tuple[LocalIdentity, int, int]) -> None:
        self.assertEqual(self.engine_binding(), before)
        self.assertEqual((self.server.login_attempt_count, self.server.login_count), (0, 0))
        self.assertEqual(len(self.server.identities), 2)
        self.assertFalse((self.root / "inbox.db").exists())
        self.assert_passive()

    async def test_restarts_fresh_flow_when_ready_wait_is_interrupted_and_controls_replay(
        self,
    ) -> None:
        """Given canceled Ready; When old controls replay; Then fail closed and repeat fresh."""
        before = self.engine_binding()
        self.ready_release.clear()
        user, device_id = next(iter(self.peers))
        peer = self.peers[(user, device_id)]
        async with onboarding_sas_session(self.settings, self.server.room_id) as session:
            report, = await session.coverage()
            candidate = MatrixVerificationDevice(user, device_id, report.ed25519, report.curve25519)
            task = asyncio.create_task(session.driver.verify(candidate, self.prompts))
            try:
                async with asyncio.timeout(5):
                    await self.request_received.wait()
                    previous = self.requests[-1].transaction_id
                    flow = session.client.flow
                    assert flow is not None
                    self.assertFalse(flow.ready.is_set())
                    self.assertIsNone(flow.selected)
                    self.assertEqual(session.client.key_verifications, {})
                    self.assertEqual(session.client._issuer()._transactions, {})
                    self.assertEqual(self.prompts.challenges, [])
                    self.assertIsNone(session.state.attach_store().read_pin(user, device_id))

                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

                self.assertEqual(session.client.key_verifications, {})
                self.assertEqual(session.client._issuer()._transactions, {})
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assert_trusted(user, device_id, expected=False)
        await self.drain_remotes()
        for event_type, content in (
            ("m.key.verification.ready", MatrixVerificationReady(
                transaction_id=previous, from_device=device_id, methods=["m.sas.v1"],
            ).model_dump()),
            ("m.key.verification.done", MatrixVerificationDone(
                transaction_id=previous,
            ).model_dump()),
        ):
            with self.subTest(event_type=event_type):
                self.request_received.clear()
                repeated = self.start_verification()
                async with asyncio.timeout(5):
                    await self.request_received.wait()
                    self.assertNotEqual(self.requests[-1].transaction_id, previous)

                    await peer.client.to_device(ToDeviceMessage(
                        event_type, self.sender.user_id, self.sender.device_id, content,
                    ))
                    with self.assertRaises(MatrixSessionError):
                        await repeated

                self.assertEqual(self.prompts.challenges, [])
                self.assert_trusted(user, device_id, expected=False)
                await self.drain_remotes()
        self.ready_release.set()
        resumed = await self.verify()

        self.assertEqual(len({request.transaction_id for request in self.requests}), 4)
        self.assertEqual(self.request_recipients(), [(user, device_id)] * 4)
        self.assertEqual(len(self.prompts.challenges), 1)
        self.assertEqual([(device.user_id, device.device_id, device.authorized)
                          for device in resumed.devices], [(user, device_id, True)])
        self.assert_trusted(user, device_id)
        self.assert_retained_engine(before)

    async def test_skips_authorized_peer_when_done_wait_is_interrupted_after_native_commit(
        self,
    ) -> None:
        """Given committed native trust; When Done wait is canceled; Then fresh resume skips SAS."""
        before = self.engine_binding()
        self.done_release.clear()
        done_sent = asyncio.Event()
        send = MatrixSasDriver._send_message

        async def sending(driver: MatrixSasDriver, message: ToDeviceMessage) -> None:
            await send(driver, message)
            if message.type == "m.key.verification.done":
                done_sent.set()

        with patch.object(MatrixSasDriver, "_send_message", sending):
            task = self.start_verification()
            async with asyncio.timeout(5):
                await done_sent.wait()
                await self.peer_verified.wait()

                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        await self.drain_remotes()
        user, device_id = next(iter(self.peers))
        self.assert_trusted(user, device_id)
        with open_matrix_state(self.settings.connection, self.crypto) as state:
            pin = state.attach_store().read_pin(user, device_id)
            assert pin is not None
            keys = self.peers[(user, device_id)].identity_keys
            self.assertEqual((pin.ed25519, pin.curve25519, pin.revoked),
                             (keys["ed25519"], keys["curve25519"], False))
        records = tuple(self.server.verification_records)
        report = await self.verify()

        self.assertEqual([(device.user_id, device.device_id, device.pin,
                           device.sdk_trust, device.authorized) for device in report.devices],
                         [(user, device_id, "active", "verified", True)])
        self.assertEqual(tuple(self.server.verification_records), records)
        self.assertEqual(self.request_recipients(), [(user, device_id)])
        self.assertEqual(len(self.prompts.challenges), 1)
        self.assert_trusted(user, device_id)
        self.assert_retained_engine(before)

    async def test_rejects_rotated_peer_when_done_timeout_retained_its_previous_pin(self) -> None:
        """Given an old pin after missing Done; When peer keys rotate; Then resume fails closed."""
        before = self.engine_binding()
        self.done_release.clear()
        with (
            patch("relay_engine.infrastructure.matrix_onboarding_exchange.DONE_TIMEOUT_SECONDS", 0),
            self.assertRaises(MatrixVerificationError) as raised,
        ):
            await self.verify()
        self.assertEqual((raised.exception.reason, raised.exception.phase), ("timeout", "done"))
        await self.drain_remotes()
        user, device_id = next(iter(self.peers))
        self.assert_trusted(user, device_id)
        with open_matrix_state(self.settings.connection, self.crypto) as state:
            retained = state.attach_store().read_pin(user, device_id)
            assert retained is not None
        identity = next(item for item in self.server.identities.values()
                        if (item.user_id, item.device_id) == (user, device_id))
        self.server.one_time_keys[(user, device_id)] = {}
        async with matrix_peer(self.server, identity, self.root / "replacement") as rotated:
            replacement_keys = rotated.identity_keys
            self.assertNotEqual(replacement_keys, self.peers[(user, device_id)].identity_keys)

            with self.assertRaises(MatrixSessionError):
                await self.verify()

            with open_matrix_state(self.settings.connection, self.crypto) as state:
                store = state.attach_store()
                self.assertEqual(store.read_pin(user, device_id), retained)
                cached = store.load_device_keys()[user][device_id]
                self.assertEqual((cached.ed25519, cached.curve25519),
                                 (retained.ed25519, retained.curve25519))
                self.assertNotEqual((cached.ed25519, cached.curve25519),
                                    (replacement_keys["ed25519"], replacement_keys["curve25519"]))
                self.assertTrue(store.is_device_verified(cached))
        self.assertEqual(self.request_recipients(), [(user, device_id)])
        self.assertEqual(len(self.prompts.challenges), 1)
        self.assertEqual(len(self.prompts.prepared), 1)
        self.assert_trusted(user, device_id)
        self.assert_retained_engine(before)
