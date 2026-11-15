import asyncio
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.infrastructure.matrix_onboarding_control import MatrixVerificationReady
from relay_engine.infrastructure.matrix_onboarding_sas_driver import MatrixSasDriver
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationAccept,
    KeyVerificationStart,
    Sas,
    ToDeviceEvent,
    ToDeviceMessage,
)
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)


class MatrixOnboardingModernBindingTests(MatrixOnboardingVerificationFixture):
    def competing_start(self, transaction: str) -> ToDeviceMessage:
        peer = next(iter(self.peers.values()))
        device = peer.client.device_store[self.sender.user_id][self.sender.device_id]
        assert isinstance(device, OlmDevice)
        return Sas(peer.client.user_id, peer.client.device_id, peer.identity_keys["ed25519"],
                   device, transaction_id=transaction).start_verification()

    async def test_rejects_ready_when_another_user_claims_the_flow(self) -> None:
        """Given an exact Request; When another user sends Ready; Then no native state or trust."""
        other = await self.add_peer("zulu", "OTHER")
        self.ready_release.clear()
        task = self.start_verification()
        async with asyncio.timeout(5):
            await self.request_received.wait()

            await other.client.to_device(ToDeviceMessage(
                "m.key.verification.ready", self.sender.user_id, self.sender.device_id,
                MatrixVerificationReady(transaction_id=self.requests[-1].transaction_id,
                                        from_device="OTHER", methods=["m.sas.v1"]).model_dump(),
            ))
            with self.assertRaises(MatrixSessionError):
                await task

        self.assertEqual(self.prompts.challenges, [])
        for user, device in self.peers:
            self.assert_trusted(user, device, False)

    async def test_rejects_legacy_start_when_bound_ready_has_not_arrived(self) -> None:
        """Given Request without Ready; When a bound native Start arrives; Then refuse adoption."""
        self.ready_release.clear()
        task = self.start_verification()
        async with asyncio.timeout(5):
            await self.request_received.wait()
            peer = next(iter(self.peers.values()))

            await peer.client.to_device(self.competing_start(self.requests[-1].transaction_id))
            with self.assertRaises(MatrixSessionError):
                await task

        self.assertEqual(self.prompts.challenges, [])
        self.assert_trusted(*next(iter(self.peers)), expected=False)

    async def test_keeps_proof_when_peer_start_follows_accept_before_prompt(self) -> None:
        """Given native Accept; When a winning Start arrives before prompt; Then proof is frozen."""
        native = MatrixSasDriver._event
        checked: list[Sas] = []

        def event(driver: MatrixSasDriver, received: ToDeviceEvent) -> None:
            native(driver, received)
            if isinstance(received, KeyVerificationAccept):
                flow = driver.client.flow
                assert flow is not None and flow.selected is not None
                candidate = flow.selected
                proof = driver.client._issuer()._transactions[received.transaction_id]
                start = self.competing_start(received.transaction_id)
                incoming = ToDeviceEvent.parse_event({
                    "sender": candidate.other_olm_device.user_id,
                    "type": start.type, "content": start.content,
                })
                assert isinstance(incoming, KeyVerificationStart)

                with self.assertRaises(MatrixSessionError):
                    driver.client._handle_decrypt_to_device(incoming)

                self.assertIs(driver.client.key_verifications[received.transaction_id], candidate)
                self.assertIs(driver.client._issuer()._transactions[received.transaction_id], proof)
                self.assertFalse(proof.consumed)
                self.assertIsNone(proof.prompt)
                checked.append(candidate)

        with patch.object(MatrixSasDriver, "_event", event):
            report = await self.verify()

        self.assertEqual(len(checked), 1)
        self.assertTrue(checked[0].verified)
        self.assertTrue(report.devices[0].authorized)

    async def test_reports_peer_cancel_when_ready_wait_has_no_native_session(self) -> None:
        """Given a Request-only flow; When peer cancels; Then report peer origin without SAS."""
        self.ready_release.clear()
        task = self.start_verification()
        async with asyncio.timeout(5):
            await self.request_received.wait()
            peer = next(iter(self.peers.values()))

            await peer.client.to_device(ToDeviceMessage(
                "m.key.verification.cancel", self.sender.user_id, self.sender.device_id,
                {"transaction_id": self.requests[-1].transaction_id, "code": "m.user",
                 "reason": "Private reason"},
            ))
            with self.assertRaises(MatrixVerificationError) as raised:
                await task

        self.assertEqual((raised.exception.reason, raised.exception.phase, raised.exception.origin),
                         ("peer_canceled", "ready", "peer"))
        self.assertEqual(self.prompts.challenges, [])
        self.assert_trusted(*next(iter(self.peers)), expected=False)

    async def test_rejects_start_when_peer_changes_to_an_unsupported_method(self) -> None:
        """Given an established SAS flow; When peer sends another method; Then grant no trust."""
        self.prompts.release.clear()
        task = self.start_verification()
        async with asyncio.timeout(5):
            await self.prompts.displayed.wait()
            start = self.competing_start(self.prompts.challenges[0].transaction_id)
            start.content["method"] = "future.verification.method"
            peer = next(iter(self.peers.values()))

            await peer.client.to_device(start)
            with self.assertRaises(MatrixVerificationError) as raised:
                await task

        self.assertEqual((raised.exception.reason, raised.exception.phase),
                         ("unsupported", "start"))
        self.assertEqual(raised.exception.cancel_code, "m.unknown_method")
        self.assertIn("cancel_code=m.unknown_method", str(raised.exception).split())
        self.assert_trusted(*next(iter(self.peers)), expected=False)
