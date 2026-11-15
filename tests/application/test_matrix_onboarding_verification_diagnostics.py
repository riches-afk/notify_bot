import asyncio
from datetime import timedelta
from typing import Literal
from unittest.mock import patch

from relay_engine.domain.matrix_onboarding_verification import (
    MatrixVerificationError,
)
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_onboarding_sas_client import MatrixVerificationClient
from relay_engine.infrastructure.matrix_onboarding_sas_driver import MatrixSasDriver
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationKey,
    Sas,
    SyncResponse,
    ToDeviceEvent,
    ToDeviceMessage,
)
from relay_engine.infrastructure.matrix_sas_client import OnboardingSasClient
from relay_engine.infrastructure.matrix_sas_proof import SasPrompt
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)


class MatrixOnboardingVerificationDiagnosticTests(MatrixOnboardingVerificationFixture):
    async def test_drains_native_cancel_when_confirmation_waits_for_sync_lock(self) -> None:
        """Given queued confirmation; When native expiry wins sync; Then drain its cancellation."""
        self.prompts.release.clear()
        entered = asyncio.Event()
        handle, confirm = MatrixVerificationClient._handle_sync, MatrixSasDriver._confirm

        async def confirming(driver: MatrixSasDriver, prompt: SasPrompt) -> None:
            entered.set()
            await confirm(driver, prompt)

        async def expire(client: MatrixVerificationClient, response: SyncResponse) -> None:
            transaction = client.transaction_id
            if self.prompts.displayed.is_set() and transaction is not None:
                sas = client.key_verifications[transaction]
                sas.creation_time -= timedelta(minutes=6)
                self.prompts.release.set()
                await entered.wait()
            await handle(client, response)

        with (
            patch.object(MatrixSasDriver, "_confirm", confirming),
            patch.object(MatrixVerificationClient, "_handle_sync", expire),
            self.assertRaises(MatrixVerificationError) as raised,
        ):
            await self.verify()

        self.assertEqual(raised.exception.reason, "timeout")
        self.assertEqual(raised.exception.phase, "mac")
        self.assertEqual(raised.exception.origin, "local")
        self.assertEqual(self.server.verification_records[-1].event_type,
                         "m.key.verification.cancel")
        self.assert_trusted(*next(iter(self.peers)), expected=False)
        self.assert_passive()

    async def expire_during(self, phase: Literal["human_confirmation", "mac"]) -> None:
        handle = MatrixVerificationClient._handle_sync
        pending = self.prompts.displayed if phase == "human_confirmation" else self.peer_mac_pending

        async def expire(client: MatrixVerificationClient, response: SyncResponse) -> None:
            transaction = client.transaction_id
            if pending.is_set() and transaction is not None:
                sas = client.key_verifications.get(transaction)
                if sas is not None:
                    sas.creation_time -= timedelta(minutes=6)
            await handle(client, response)

        with (
            patch.object(MatrixVerificationClient, "_handle_sync", expire),
            self.assertRaises(MatrixVerificationError) as raised,
        ):
            await self.verify()

        self.assertEqual(raised.exception.reason, "timeout")
        self.assertEqual(raised.exception.phase, phase)
        self.assertEqual(raised.exception.origin, "local")
        self.assertEqual(raised.exception.cancel_code, "m.timeout")
        self.assertEqual(self.server.verification_records[-1].event_type,
                         "m.key.verification.cancel")
        self.assert_trusted(*next(iter(self.peers)), expected=False)
        self.assert_passive()

    async def test_keeps_human_phase_when_native_expiry_interrupts_comparison(self) -> None:
        """Given a pending comparison; When native SAS expires; Then report that exact phase."""
        self.prompts.release.clear()

        await self.expire_during("human_confirmation")

    async def test_keeps_mac_phase_when_native_expiry_interrupts_peer_confirmation(self) -> None:
        """Given local confirmation only; When native SAS expires; Then report MAC, not success."""
        self.peer_mac_release.clear()

        await self.expire_during("mac")

    async def test_reports_local_timeout_when_native_expiry_has_same_mxid_as_peer(self) -> None:
        """Given a trusted receiver; When a same-MXID SAS expires locally; Then blame no peer."""
        await self.verify()
        await self.add_peer("sender", "SIBLING")
        initiate = OnboardingSasClient.initiate_sas

        async def expire(
            client: OnboardingSasClient, peer: VerifiedMatrixDevice,
            *, transaction_id: str | None = None,
        ) -> ToDeviceMessage:
            start = await initiate(client, peer, transaction_id=transaction_id)
            transaction = start.content["transaction_id"]
            assert isinstance(transaction, str)
            client.key_verifications[transaction].creation_time -= timedelta(minutes=6)
            return start

        with (
            patch.object(OnboardingSasClient, "initiate_sas", expire),
            self.assertRaises(MatrixVerificationError) as raised,
        ):
            await self.verify()

        self.assertEqual(raised.exception.reason, "timeout")
        self.assertEqual(raised.exception.origin, "local")
        self.assertEqual(raised.exception.cancel_code, "m.timeout")
        self.assert_trusted(self.sender.user_id, "SIBLING", False)
        self.assert_trusted(self.server.account("receiver").user_id, "PEER")
        self.assert_passive()

    async def test_reports_local_protocol_cancel_when_native_commitment_fails(self) -> None:
        """Given real native peers; When the received key violates commitment; Then trust none."""
        receive = Sas.receive_key_event

        def corrupt(sas: Sas, event: KeyVerificationKey) -> None:
            if sas.own_device == self.sender.device_id:
                broken = ToDeviceEvent.parse_event({
                    "type": "m.key.verification.key", "sender": event.sender,
                    "content": {"transaction_id": event.transaction_id, "key": "PRIVATE_KEY"},
                })
                assert isinstance(broken, KeyVerificationKey)
                receive(sas, broken)
            else:
                receive(sas, event)

        with (
            patch.object(Sas, "receive_key_event", corrupt),
            self.assertRaises(MatrixVerificationError) as raised,
        ):
            await self.verify()

        self.assertEqual(raised.exception.reason, "protocol_canceled")
        self.assertEqual(raised.exception.phase, "key")
        self.assertEqual(raised.exception.origin, "local")
        self.assertEqual(raised.exception.cancel_code, "m.mismatched_commitment")
        self.assertNotIn("PRIVATE_KEY", str(raised.exception))
        self.assertEqual(self.prompts.challenges, [])
        self.assertEqual(self.server.verification_records[-1].event_type,
                         "m.key.verification.cancel")
        self.assert_trusted(*next(iter(self.peers)), expected=False)
        self.assert_passive()

    async def test_reports_missing_session_when_native_state_disappears(self) -> None:
        """Given native Start; When state disappears without Cancel; Then blame no peer."""
        handle = MatrixVerificationClient._handle_sync

        async def discard(client: MatrixVerificationClient, response: SyncResponse) -> None:
            await handle(client, response)
            transaction = client.transaction_id
            if transaction is not None and client.flow is not None and client.flow.selected:
                client.key_verifications.pop(transaction, None)

        with (
            patch.object(MatrixVerificationClient, "_handle_sync", discard),
            self.assertRaises(MatrixVerificationError) as raised,
        ):
            await self.verify()

        self.assertEqual(raised.exception.reason, "session_missing")
        self.assertEqual(raised.exception.origin, "local")
        self.assertEqual(raised.exception.phase, "accept")
        self.assertIsNone(raised.exception.cancel_code)
        self.assert_trusted(*next(iter(self.peers)), expected=False)
        self.assert_passive()

    async def test_drains_timeout_cancel_when_a_native_key_is_already_queued(self) -> None:
        """Given queued native Key; When expiry queues Cancel; Then drain Cancel before failure."""
        handle = MatrixVerificationClient._handle_sync
        expired = False

        async def expire(client: MatrixVerificationClient, response: SyncResponse) -> None:
            nonlocal expired
            await handle(client, response)
            olm, transaction = client.olm, client.transaction_id
            if (not expired and olm is not None and transaction is not None
                    and any(message.type == "m.key.verification.key"
                            for message in olm.outgoing_to_device_messages)):
                expired = True
                client.key_verifications[transaction].creation_time -= timedelta(minutes=6)
                await handle(client, SyncResponse.from_dict({
                    "next_batch": "expiry-after-queued-key", "rooms": {},
                }))

        with (
            patch.object(MatrixVerificationClient, "_handle_sync", expire),
            self.assertRaises(MatrixVerificationError) as raised,
        ):
            await self.verify()

        self.assertTrue(expired)
        self.assertEqual((raised.exception.reason, raised.exception.origin), ("timeout", "local"))
        self.assertEqual(self.server.verification_records[-1].event_type,
                         "m.key.verification.cancel")
        self.assert_trusted(*next(iter(self.peers)), expected=False)
