from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixVerifying
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.infrastructure.matrix_onboarding_files import (
    read_matrix_onboarding_state,
)
from relay_engine.infrastructure.matrix_onboarding_sas_client import MatrixVerificationClient
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationEvent,
    SyncResponse,
    ToDeviceEvent,
)
from tests.infrastructure.matrix_sas_fixture import SasExchangeFixture
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_flows import complete_tofu
from tests.manual.matrix_onboard_process import onboard_process


class MatrixOnboardDepartedResumeCliTests(IsolatedAsyncioTestCase):
    async def test_refuses_departure_when_full_room_trust_is_already_committed(self) -> None:
        """Given full-room trust; When a peer departs before resume; Then never shrink trust."""
        async with onboard_scenario(peers=2) as fixture:
            ready = await complete_tofu(fixture)
            departed = fixture.peers[0]
            store_inode = (fixture.crypto / "crypto.db").stat().st_ino
            fixture.server.hidden_devices.add((departed.identity.user_id,
                                               departed.identity.device_id))
            fixture.server.members[departed.identity.user_id] = "leave"

            async with onboard_process(
                fixture.arguments(resume=True), fixture.environment(),
            ) as resumed:
                self.assertEqual(await resumed.finish(), 1)
                fixture.assert_private_output(resumed)

            retained = read_matrix_onboarding_state(fixture.credentials)
            self.assertIsInstance(retained, MatrixVerifying)
            self.assertTrue(ready.model_dump(exclude={"phase"})
                            == retained.model_dump(exclude={"phase"}))
            self.assertEqual(fixture.server.login_count, 1)
            self.assertEqual(fixture.server.login_attempt_count, 1)
            self.assertEqual((fixture.crypto / "crypto.db").stat().st_ino, store_inode)
            fixture.assert_passive()


class MatrixOnboardPreselectionSyncTests(SasExchangeFixture):
    async def test_rejects_unsolicited_events_when_exact_peer_is_selected(self) -> None:
        """Given an exact peer; When unsolicited SAS arrives; Then bind or trust nothing."""
        start = self.remote.start_verification()
        await self.exchange()
        client = MatrixVerificationClient(self.client.settings, self.client.policy)
        self.addAsyncCleanup(client.close)
        client.intended = self.prompt.peer

        for message, transaction in (
            (start, None), (start, self.transaction),
            (self.remote_mac(), None), (self.remote_mac(), "unrelated"),
        ):
            with self.subTest(event=message.type, seeded=transaction is not None):
                client.transaction_id = transaction

                with self.assertRaises(MatrixSessionError):
                    client._handle_decrypt_to_device(self.event(message))

                self.assertEqual(client.transaction_id, transaction)
                self.assert_untrusted()

    async def test_skips_refresh_when_native_start_or_mac_precedes_peer_selection(self) -> None:
        """Given queued native events; When no peer is selected; Then skip key fetches and trust."""
        start = self.remote.start_verification()
        await self.exchange()
        client = MatrixVerificationClient(self.client.settings, self.client.policy)
        self.addAsyncCleanup(client.close)
        received: list[ToDeviceEvent] = []
        client.add_to_device_callback(received.append, KeyVerificationEvent)
        for sequence, message in enumerate((start, self.remote_mac())):
            with self.subTest(event=message.type):
                response = SyncResponse.from_dict({
                    "next_batch": str(sequence), "rooms": {},
                    "to_device": {"events": [self.event(message).source]},
                })

                with patch.object(client, "_refresh", side_effect=AssertionError(
                    "Out-of-session native events must not fetch signing keys",
                )) as refresh:
                    await client._handle_sync(response)

                refresh.assert_not_awaited()
                self.assertEqual(received, [])
                self.assertIsNone(client.transaction_id)
                self.assert_untrusted()

    async def test_rejects_modern_events_when_queued_before_peer_selection(self) -> None:
        """Given mixed events; When no peer is selected; Then modern events remain unsupported."""
        client = MatrixVerificationClient(self.client.settings, self.client.policy)
        self.addAsyncCleanup(client.close)
        start = self.event(self.remote.start_verification())
        for suffix in ("request", "ready", "done"):
            with self.subTest(event=suffix):
                response = SyncResponse.from_dict({
                    "next_batch": suffix, "rooms": {},
                    "to_device": {"events": [start.source, {
                        "sender": self.peer.user_id, "type": "m.key.verification." + suffix,
                        "content": {"transaction_id": "modern", "from_device": self.peer.id},
                    }]},
                })

                with patch.object(client, "_refresh", side_effect=AssertionError(
                    "Out-of-session native events must not fetch signing keys",
                )), self.assertRaises(MatrixVerificationError) as raised:
                    await client._handle_sync(response)

                self.assertEqual(raised.exception.reason, "unsupported")
                self.assert_untrusted()

    async def test_propagates_refresh_failure_when_an_intended_peer_is_active(self) -> None:
        """Given selected peer SAS; When fresh keys fail; Then propagate instead of discarding."""
        await self.exchange()
        client = MatrixVerificationClient(self.client.settings, self.client.policy)
        self.addAsyncCleanup(client.close)
        client.intended = self.prompt.peer
        response = SyncResponse.from_dict({
            "next_batch": "active", "rooms": {},
            "to_device": {"events": [self.event(self.remote_mac()).source]},
        })
        failure = MatrixSessionError("permanent")

        with patch.object(client, "_refresh", side_effect=failure), self.assertRaises(
            MatrixSessionError,
        ) as raised:
            await client._handle_sync(response)

        self.assertIs(raised.exception, failure)
        self.assert_untrusted()
