import asyncio

from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)
from tests.manual.matrix_onboarding_nio import ToDeviceMessage


class MatrixOnboardingVerificationFailureTests(MatrixOnboardingVerificationFixture):
    async def test_keeps_untrusted_when_operator_rejects_emoji(self) -> None:
        """Given established native SAS; When emoji is rejected; Then persist no trust."""
        self.prompts.decision = "reject"

        with self.assertRaises(MatrixVerificationError) as raised:
            await self.verify()

        self.assertEqual(raised.exception.reason, "rejected")
        self.assertEqual(raised.exception.phase, "human_confirmation")
        self.assertEqual(raised.exception.origin, "local")
        self.assertEqual(raised.exception.cancel_code, "m.mismatched_sas")
        device = self.prompts.prepared[0]
        self.assert_trusted(device.user_id, device.device_id, False)
        self.assertEqual(self.server.verification_records[-1].event_type,
                         "m.key.verification.cancel")
        self.assert_passive()

    async def test_keeps_untrusted_when_operator_cancels(self) -> None:
        """Given established native SAS; When the operator cancels; Then persist no trust."""
        self.prompts.decision = "cancel"

        with self.assertRaises(MatrixVerificationError) as raised:
            await self.verify()

        self.assertEqual(raised.exception.reason, "canceled")
        self.assertEqual(raised.exception.phase, "human_confirmation")
        self.assertEqual(raised.exception.origin, "local")
        self.assertEqual(raised.exception.cancel_code, "m.user")
        device = self.prompts.prepared[0]
        self.assert_trusted(device.user_id, device.device_id, False)
        self.assert_passive()

    async def test_keeps_untrusted_when_operator_gives_no_affirmative(self) -> None:
        """Given peer-confirmed SAS; When no affirmative is returned; Then persist no trust."""
        self.prompts.decision = None
        self.prompts.local_first = False

        with self.assertRaises(MatrixVerificationError):
            await self.verify()

        device = self.prompts.prepared[0]
        self.assert_trusted(device.user_id, device.device_id, False)
        self.assertFalse(any(record.sender == (self.sender.user_id, self.sender.device_id)
                             and record.event_type == "m.key.verification.mac"
                             for record in self.server.verification_records))

    async def test_aborts_prompt_when_peer_cancels_while_human_is_pending(self) -> None:
        """Given a pending async comparison; When peer cancels; Then sync interrupts the prompt."""
        error = await self.cancel_during_prompt("m.user")

        self.assertEqual(error.reason, "peer_canceled")
        self.assertEqual(error.phase, "human_confirmation")
        self.assertEqual(error.origin, "peer")
        self.assertEqual(error.cancel_code, "m.user")

    async def cancel_during_prompt(self, code: str) -> MatrixVerificationError:
        self.prompts.release.clear()
        task = self.start_verification()
        async with asyncio.timeout(10):
            await self.prompts.displayed.wait()
            challenge = self.prompts.challenges[0]
            peer = self.peers[(challenge.device.user_id, challenge.device.device_id)]

            await peer.client.to_device(ToDeviceMessage(
                "m.key.verification.cancel", self.sender.user_id, self.sender.device_id,
                {"transaction_id": challenge.transaction_id, "code": code,
                 "reason": "PRIVATE_REMOTE_REASON"},
            ))
            with self.assertRaises(MatrixVerificationError) as raised:
                await task

        self.assert_trusted(challenge.device.user_id, challenge.device.device_id, False)
        self.assertNotIn("PRIVATE_REMOTE_REASON", str(raised.exception))
        self.assertNotIn(challenge.transaction_id, str(raised.exception))
        self.assert_passive()
        return raised.exception

    async def test_reports_peer_origin_when_same_account_peer_sends_timeout(self) -> None:
        """Given a same-MXID peer; When its wire Cancel says timeout; Then retain peer origin."""
        await self.verify()
        await self.add_peer("sender", "SIBLING")
        self.prompts.challenges.clear()
        self.prompts.displayed.clear()

        error = await self.cancel_during_prompt("m.timeout")

        self.assertEqual(error.reason, "peer_canceled")
        self.assertEqual(error.origin, "peer")
        self.assertEqual(error.cancel_code, "m.timeout")
        self.assertEqual(error.phase, "human_confirmation")
        self.assert_trusted(self.server.account("receiver").user_id, "PEER")

    async def test_redacts_code_when_peer_cancel_has_private_content(self) -> None:
        """Given untrusted code/reason text; When peer cancels; Then expose only safe metadata."""
        error = await self.cancel_during_prompt("PRIVATE_REMOTE_CODE\nphase=mac")

        self.assertEqual(error.reason, "peer_canceled")
        self.assertEqual(error.origin, "peer")
        self.assertIsNone(error.cancel_code)
        self.assertNotIn("PRIVATE_REMOTE_CODE", str(error))

    async def test_resumes_same_identity_when_interrupted_before_confirmation(self) -> None:
        """Given a displayed live comparison; When interrupted and reopened; Then redo only SAS."""
        self.prompts.release.clear()
        task = self.start_verification()
        async with asyncio.timeout(10):
            await self.prompts.displayed.wait()
            device = self.prompts.prepared[0]

            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assert_trusted(device.user_id, device.device_id, False)
        await self.drain_remotes()
        self.prompts.release.set()
        report = await self.verify()
        self.assertTrue(report.devices[0].authorized)
        self.assert_trusted(device.user_id, device.device_id)
        self.assert_passive()

    async def test_fails_actionably_when_peer_sends_modern_request_ready_or_done(self) -> None:
        """Given unsupported native unknown events; When received; Then fail instead of hanging."""
        for suffix in ("request", "ready", "done"):
            with self.subTest(event=suffix):
                user_id, device_id = next(iter(self.peers))
                peer = self.peers[(user_id, device_id)]
                await peer.client.to_device(ToDeviceMessage(
                    "m.key.verification." + suffix, self.sender.user_id, self.sender.device_id,
                    {"transaction_id": "unsupported", "from_device": device_id},
                ))

                with self.assertRaises(MatrixVerificationError) as raised:
                    await self.verify()

                self.assertEqual(raised.exception.reason, "unsupported")
                self.assertEqual(raised.exception.phase, "preparation")
                self.assertEqual(raised.exception.origin, "peer")
                self.assertIsNone(raised.exception.cancel_code)
                self.assert_trusted(user_id, device_id, False)
