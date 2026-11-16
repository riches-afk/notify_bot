import asyncio
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.matrix_onboarding import (
    MatrixLoginPending,
    MatrixProvisioning,
    MatrixVerifying,
)
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_onboarding_state
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_process import onboard_process
from tests.manual.matrix_onboarding_nio import ToDeviceMessage
from tests.manual.matrix_state import MatrixFault


class MatrixOnboardCliFailureTests(IsolatedAsyncioTestCase):
    async def test_grants_no_trust_when_room_encryption_is_not_megolm(self) -> None:
        """Given an unsupported room; When observing first use; Then no trust or ready is saved."""
        async with onboard_scenario() as fixture:
            fixture.server.encryption_algorithm = "unsupported"
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                await fixture.login(child)
                self.assertEqual(await child.finish(), 1)
                retained = read_matrix_onboarding_state(fixture.credentials)
                assert isinstance(retained, MatrixProvisioning)
                with open_matrix_state(retained.connection(), fixture.crypto) as state:
                    peer = fixture.peers[0].identity
                    self.assertIsNone(state.attach_store().read_pin(peer.user_id, peer.device_id))
                fixture.assert_private_output(child)
                fixture.assert_passive()

    async def test_emits_safe_diagnostics_when_peer_cancels_pending_comparison(self) -> None:
        """Given native SAS in a PTY; When a peer cancels; Then stderr has only safe tokens."""
        for code, expected in (("m.timeout", "m.timeout"), ("PRIVATE_CANCEL_CODE", "none")):
            with self.subTest(code=code):
                async with (
                    onboard_scenario() as fixture,
                    onboard_process(
                        fixture.arguments(trust_mode="sas"), fixture.environment(),
                    ) as child,
                ):
                    await fixture.login(child)
                    peer = fixture.peers[0]
                    remote = await fixture.comparison(child, peer)
                    try:
                        retained = read_matrix_onboarding_state(fixture.credentials)
                        assert isinstance(retained, MatrixVerifying)
                        transaction = next(iter(peer.peer.client.key_verifications))
                        await peer.peer.client.to_device(ToDeviceMessage(
                            "m.key.verification.cancel", retained.user_id, retained.device_id,
                            {"transaction_id": transaction, "code": code,
                             "reason": "PRIVATE_CANCEL_REASON"},
                        ))

                        self.assertEqual(await child.finish(), 1)

                        diagnostic = child.output.split("Verification [", 1)[1]
                        self.assertIn("peer_canceled]", diagnostic)
                        self.assertIn("phase=human_confirmation", diagnostic)
                        self.assertIn("origin=peer", diagnostic)
                        self.assertIn(f"cancel_code={expected}", diagnostic.split())
                        for private in ("PRIVATE_CANCEL_CODE", "PRIVATE_CANCEL_REASON", transaction,
                                        retained.user_id, retained.device_id):
                            self.assertNotIn(private, diagnostic)
                        retained = read_matrix_onboarding_state(fixture.credentials)
                        self.assertIsInstance(retained, MatrixVerifying)
                        assert isinstance(retained, MatrixVerifying)
                        with open_matrix_state(retained.connection(), fixture.crypto) as state:
                            self.assertIsNone(state.attach_store().read_pin(
                                peer.identity.user_id, peer.identity.device_id,
                            ))
                        fixture.assert_private_output(child)
                        fixture.assert_passive()
                    finally:
                        remote.cancel()
                        await asyncio.gather(remote, return_exceptions=True)

    async def test_grants_no_trust_when_native_comparison_answer_is_not_explicit_yes(self) -> None:
        """Given peer MACs; When input cancels, defaults or ends; Then it never grants trust."""
        for answer in ("\n", "cancel\n", "maybe\n", "\x04"):
            with self.subTest(answer=repr(answer)):
                async with (
                    onboard_scenario() as fixture,
                    onboard_process(
                        fixture.arguments(trust_mode="sas"), fixture.environment(),
                    ) as child,
                ):
                    await fixture.login(child)
                    remote = await fixture.comparison(child, fixture.peers[0])
                    try:
                        child.send(answer)
                        self.assertEqual(await child.finish(), 1)
                    finally:
                        remote.cancel()
                        await asyncio.gather(remote, return_exceptions=True)
                    retained = read_matrix_onboarding_state(fixture.credentials)
                    self.assertIsInstance(retained, MatrixVerifying)
                    assert isinstance(retained, MatrixVerifying)
                    with open_matrix_state(retained.connection(), fixture.crypto) as state:
                        peer = fixture.peers[0].identity
                        self.assertIsNone(state.attach_store().read_pin(
                            peer.user_id, peer.device_id,
                        ))
                    fixture.assert_private_output(child)
                    fixture.assert_passive()

    async def test_refuses_relogin_when_login_ack_is_uncertain_and_resume_is_explicit(self) -> None:
        """Given accepted login without ACK; When resuming; Then do not silently create a device."""
        async with onboard_scenario(peers=0) as fixture:
            fixture.server.onboarding_faults["login"] = MatrixFault(disconnect=True)
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                await child.expect(b"user ID: ")
                child.send(fixture.server.account("sender").user_id + "\n")
                await child.expect(b"[y/N]: ")
                child.send("yes\n")
                await child.expect(b"Password: ")
                child.send(fixture.server.account("sender").password + "\n")
                self.assertEqual(await child.finish(), 1)
                self.assertIsInstance(read_matrix_onboarding_state(fixture.credentials),
                                      MatrixLoginPending)
                fixture.assert_private_output(child)
            async with onboard_process(
                fixture.arguments(resume=True), fixture.environment(),
            ) as resumed:
                self.assertEqual(await resumed.finish(), 1)
                self.assertEqual(fixture.server.login_count, 1)
                self.assertEqual(fixture.server.login_attempt_count, 1)
                self.assertFalse(fixture.crypto.exists())
                fixture.assert_private_output(resumed)
                fixture.assert_passive()

    async def test_redacts_sdk_error_when_login_is_denied_after_provider_response(self) -> None:
        """Given a provider error body; When displayed; Then only a safe category is emitted."""
        async with onboard_scenario(peers=0) as fixture:
            fixture.server.onboarding_faults["login"] = MatrixFault(status=403)
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                await child.expect(b"user ID: ")
                child.send(fixture.server.account("sender").user_id + "\n")
                await child.expect(b"[y/N]: ")
                child.send("yes\n")
                await child.expect(b"Password: ")
                child.send(fixture.server.account("sender").password + "\n")
                self.assertEqual(await child.finish(), 1)
                self.assertNotIn("Synthetic fixture failure", child.output)
                fixture.assert_private_output(child)
                fixture.assert_passive()
