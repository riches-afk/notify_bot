from unittest.mock import patch

from relay_engine.infrastructure.matrix_onboarding_sas_driver import MatrixSasDriver
from relay_engine.infrastructure.matrix_sas_api import Sas, ToDeviceMessage
from relay_engine.infrastructure.matrix_sas_proof import SasPrompt
from tests.application.matrix_onboarding_verification_fixture import (
    MatrixOnboardingVerificationFixture,
)


class MatrixOnboardingModernRoleTests(MatrixOnboardingVerificationFixture):
    async def test_responds_natively_when_ready_and_start_arrive_in_one_sync(self) -> None:
        """Given bound Ready plus Start; When one sync delivers both; Then use native responder."""
        self.peer_starts = True
        pump = MatrixSasDriver._pump

        async def batch(driver: MatrixSasDriver) -> None:
            await self.peer_start_sent.wait()
            await pump(driver)

        with patch.object(MatrixSasDriver, "_pump", batch):
            report = await self.verify()

        self.assertTrue(report.devices[0].authorized)
        local = self.sender.user_id, self.sender.device_id
        sent = [record.event_type for record in self.server.verification_records
                if record.sender == local]
        self.assertEqual(sent, ["m.key.verification.request", "m.key.verification.accept",
                                "m.key.verification.key", "m.key.verification.mac",
                                "m.key.verification.done"])
        self.assert_passive()

    async def simultaneous_exchange(self, user: str, device: str) -> None:
        if (user, device) != ("receiver", "PEER"):
            initial = next(iter(self.peers))
            self.server.members[initial[0]] = "leave"
            self.server.hidden_devices.add(initial)
            await self.add_peer(user, device)
        self.simultaneous = True
        peer_pair = self.server.account(user).user_id, device
        if (self.sender.user_id, self.sender.device_id) < peer_pair:
            self.start_duplicates = 2
        send, confirm = MatrixSasDriver._send_message, MatrixSasDriver._confirm
        candidates: list[Sas] = []
        selected: list[Sas] = []

        async def sending(driver: MatrixSasDriver, message: ToDeviceMessage) -> None:
            await send(driver, message)
            if message.type == "m.key.verification.start":
                flow = driver.client.flow
                assert flow is not None and flow.selected is not None
                candidates.append(flow.selected)
                self.local_start_sent.set()
                await self.peer_start_sent.wait()

        async def confirming(driver: MatrixSasDriver, prompt: SasPrompt) -> None:
            flow = driver.client.flow
            assert flow is not None and flow.selected is not None
            selected.append(flow.selected)
            await confirm(driver, prompt)

        with (
            patch.object(MatrixSasDriver, "_send_message", sending),
            patch.object(MatrixSasDriver, "_confirm", confirming),
        ):
            report = await self.verify()

        peer = self.server.account(user).user_id, device
        local_wins = (self.sender.user_id, self.sender.device_id) < peer
        self.assertEqual(len(candidates), 1)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0].we_started_it, local_wins)
        self.assertEqual(candidates[0] is selected[0], local_wins)
        self.assertFalse(candidates[0].canceled)
        self.assertTrue(selected[0].verified)
        self.assertTrue(report.devices[0].authorized)
        self.assert_trusted(*peer)
        self.assertFalse(any(record.event_type == "m.key.verification.cancel"
                             for record in self.server.verification_records))
        self.assert_passive()

    async def test_keeps_local_candidate_when_our_user_wins_simultaneous_start(self) -> None:
        """Given simultaneous native Starts; When our user sorts first; Then retain our proof."""
        await self.simultaneous_exchange("zulu", "PEER")

    async def test_retires_local_candidate_when_peer_user_wins_simultaneous_start(self) -> None:
        """Given pristine native Start; When peer user sorts first; Then capture responder proof."""
        await self.simultaneous_exchange("receiver", "PEER")

    async def test_uses_device_order_when_our_same_user_device_wins(self) -> None:
        """Given same-user Starts; When ENGINE sorts before ZZ; Then retain the native initiator."""
        await self.simultaneous_exchange("sender", "ZZ")

    async def test_uses_device_order_when_peer_same_user_device_wins(self) -> None:
        """Given same-user Starts; When A sorts before ENGINE; Then capture native responder."""
        await self.simultaneous_exchange("sender", "A")
