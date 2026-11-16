import asyncio
from unittest.mock import patch

from pydantic import JsonValue

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.infrastructure.matrix_onboarding_control import (
    MatrixVerificationDone,
    MatrixVerificationReady,
)
from relay_engine.infrastructure.matrix_onboarding_sas_driver import MatrixSasDriver
from relay_engine.infrastructure.matrix_sas_api import Sas, ToDeviceMessage
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)


class MatrixOnboardingModernControlTests(MatrixOnboardingVerificationFixture):
    async def send_control(self, kind: str, content: dict[str, JsonValue]) -> None:
        peer = next(iter(self.peers.values()))
        await peer.client.to_device(ToDeviceMessage(
            "m.key.verification." + kind, self.sender.user_id, self.sender.device_id, content,
        ))

    async def test_accepts_advertisement_when_unknown_qr_and_sas_methods_coexist(self) -> None:
        """Given mixed method names; When SAS intersects; Then native emoji still completes."""
        self.ready_methods = ["m.qr_code.show.v1", "future.method", "m.sas.v1"]

        report = await self.verify()

        self.assertTrue(report.devices[0].authorized)
        self.assertEqual(len(self.prompts.challenges), 1)
        self.assert_passive()

    async def test_rejects_ready_when_exact_device_or_flow_binding_differs(self) -> None:
        """Given a pending Request; When Ready is misbound; Then no native proof is created."""
        self.ready_release.clear()
        wrong = await self.add_peer("receiver", "WRONG")
        for wrong_device in (True, False):
            with self.subTest(wrong_device=wrong_device):
                self.request_received.clear()
                task = self.start_verification()
                async with asyncio.timeout(5):
                    await self.request_received.wait()
                    request = self.requests[-1]

                    sender = wrong if wrong_device else next(iter(self.peers.values()))
                    await sender.client.to_device(ToDeviceMessage(
                        "m.key.verification.ready", self.sender.user_id, self.sender.device_id,
                        MatrixVerificationReady(
                            transaction_id=request.transaction_id if wrong_device else "wrong-flow",
                            from_device=sender.client.device_id, methods=["m.sas.v1"],
                        ).model_dump(),
                    ))
                    with self.assertRaises(MatrixSessionError):
                        await task

                await self.drain_remotes()
                self.assertEqual(self.prompts.challenges, [])
                self.assert_trusted(*next(iter(self.peers)), expected=False)

    async def test_rejects_controls_when_request_done_or_ready_has_no_sas(self) -> None:
        """Given a Request; When controls cannot authorize SAS; Then neither prompt nor pin."""
        self.ready_release.clear()
        for kind in ("request", "done", "ready", "malformed"):
            with self.subTest(kind=kind):
                self.request_received.clear()
                task = self.start_verification()
                async with asyncio.timeout(5):
                    await self.request_received.wait()
                    transaction = self.requests[-1].transaction_id
                    content: dict[str, JsonValue] = {"transaction_id": transaction}
                    if kind in {"ready", "request"}:
                        content.update(from_device="PEER", methods=["m.qr_code.show.v1"])
                    if kind == "request":
                        content.update(timestamp=1, methods=["m.sas.v1"])

                    await self.send_control("ready" if kind == "malformed" else kind, content)
                    with self.assertRaises(MatrixVerificationError) as raised:
                        await task

                self.assertIn(raised.exception.cancel_code,
                              {"m.unexpected_message", "m.unknown_method", "m.invalid_message"})
                await self.drain_remotes()
                self.assertEqual(self.prompts.challenges, [])
                self.assert_trusted(*next(iter(self.peers)), expected=False)

    async def test_times_out_without_native_cancel_when_ready_never_arrives(self) -> None:
        """Given no Ready; When its bounded wait expires; Then scoped Cancel needs no SDK Sas."""
        self.ready_release.clear()

        with (
            patch("relay_engine.infrastructure.matrix_onboarding_exchange.READY_TIMEOUT_SECONDS",
                  0),
            self.assertRaises(MatrixVerificationError) as raised,
        ):
            await self.verify()

        self.assertEqual((raised.exception.reason, raised.exception.phase), ("timeout", "ready"))
        local = self.sender.user_id, self.sender.device_id
        self.assertEqual([record.event_type for record in self.server.verification_records
                          if record.sender == local],
                         ["m.key.verification.request", "m.key.verification.cancel"])
        self.assert_trusted(*next(iter(self.peers)), expected=False)

    async def test_rejects_forged_done_when_human_confirmation_is_pending(self) -> None:
        """Given a prompt; When forged Done arrives; Then MAC and consent remain required."""
        self.prompts.release.clear()
        task = self.start_verification()
        async with asyncio.timeout(5):
            await self.prompts.displayed.wait()

            await self.send_control("done", MatrixVerificationDone(
                transaction_id=self.prompts.challenges[0].transaction_id,
            ).model_dump())
            with self.assertRaises(MatrixVerificationError) as raised:
                await task

        self.assertEqual(raised.exception.cancel_code, "m.unexpected_message")
        self.assert_trusted(*next(iter(self.peers)), expected=False)

    async def test_retains_native_pins_when_peer_done_is_missing_and_resume_rechecks(self) -> None:
        """Given completed native trust; When Done times out; Then retain pins for fresh resume."""
        self.done_release.clear()
        with (
            patch("relay_engine.infrastructure.matrix_onboarding_exchange.DONE_TIMEOUT_SECONDS", 0),
            self.assertRaises(MatrixVerificationError) as raised,
        ):
            await self.verify()

        self.assertEqual((raised.exception.reason, raised.exception.phase), ("timeout", "done"))
        self.assert_trusted(*next(iter(self.peers)))
        await self.drain_remotes()
        self.assertEqual(len(self.prompts.challenges), 1)
        before = len(self.server.verification_records)
        await self.send_control("done", MatrixVerificationDone(
            transaction_id=self.requests[-1].transaction_id,
        ).model_dump())
        report = await self.verify()
        self.assertTrue(report.devices[0].authorized)
        self.assertEqual(len(self.prompts.challenges), 1)
        self.assertEqual(len(self.server.verification_records), before + 1)

    async def test_reports_done_phase_when_completed_peer_sends_malformed_done(self) -> None:
        """Given proven native trust; When Done is malformed; Then retain pins and report Done."""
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
                await self.send_control("done", {
                    "transaction_id": self.requests[-1].transaction_id,
                    "unexpected": "PRIVATE_DONE_VALUE",
                })
                with self.assertRaises(MatrixVerificationError) as raised:
                    await task

        self.assertEqual((raised.exception.reason, raised.exception.phase,
                          raised.exception.origin, raised.exception.cancel_code),
                         ("protocol_canceled", "done", "peer", "m.invalid_message"))
        self.assertNotIn("PRIVATE_DONE_VALUE", str(raised.exception))
        self.assert_trusted(*next(iter(self.peers)))
        self.assert_passive()

    async def test_keeps_captured_proof_when_winning_peer_start_arrives_after_prompt(self) -> None:
        """Given a displayed prompt; When a late winning Start arrives; Then never replace proof."""
        self.prompts.release.clear()
        task = self.start_verification()
        async with asyncio.timeout(5):
            await self.prompts.displayed.wait()
            peer = next(iter(self.peers.values()))
            device = peer.client.device_store[self.sender.user_id][self.sender.device_id]
            assert isinstance(device, OlmDevice)
            transaction = self.prompts.challenges[0].transaction_id
            competing = Sas(peer.client.user_id, peer.client.device_id,
                            peer.identity_keys["ed25519"], device, transaction_id=transaction)

            await peer.client.to_device(competing.start_verification())
            with self.assertRaises(MatrixSessionError):
                await task

        self.assertEqual(len(self.prompts.challenges), 1)
        self.assert_trusted(*next(iter(self.peers)), expected=False)
