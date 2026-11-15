import asyncio
import signal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixVerifying
from relay_engine.infrastructure.matrix_api import ToDeviceResponse
from relay_engine.infrastructure.matrix_onboarding_files import (
    read_matrix_credentials,
    read_matrix_onboarding_state,
)
from relay_engine.infrastructure.matrix_onboarding_sas_client import MatrixVerificationClient
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationEvent,
    Sas,
    SyncResponse,
    ToDeviceEvent,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.infrastructure.matrix_sas_fixture import SasExchangeFixture
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_flows import complete_tofu
from tests.manual.matrix_onboard_process import onboard_process
from tests.manual.matrix_onboarding_nio import ToDeviceMessage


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
                fixture.arguments(resume=True, trust_mode="tofu"), fixture.environment(),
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

    async def test_resumes_sibling_when_departed_peer_has_queued_native_mac(self) -> None:
        """Given interrupted SAS and a departed MAC; When resuming; Then verify only the sibling."""
        async with onboard_scenario(peers=2) as fixture:
            departed, sibling = fixture.peers
            async with onboard_process(
                fixture.arguments(trust_mode="sas"), fixture.environment(),
            ) as child:
                await fixture.login(child)
                remote = await fixture.comparison(child, departed)
                try:
                    async with asyncio.timeout(5):
                        await departed.confirmed.wait()
                    sas = next(reversed(departed.peer.client.key_verifications.values()))
                    assert isinstance(sas, Sas)
                    mac = sas.get_mac()
                    assert isinstance(mac, ToDeviceMessage)
                    child.interrupt(signal.SIGTERM)
                    self.assertEqual(await child.finish(), 1)
                    fixture.assert_private_output(child)
                finally:
                    remote.cancel()
                    await asyncio.gather(remote, return_exceptions=True)
            retained = read_matrix_onboarding_state(fixture.credentials)
            assert isinstance(retained, MatrixVerifying)
            with open_matrix_state(retained.connection(), fixture.crypto) as state:
                identity = state.identity
                self.assertIsNone(state.attach_store().read_pin(
                    departed.identity.user_id, departed.identity.device_id,
                ))
            store_inode = (fixture.crypto / "crypto.db").stat().st_ino
            self.assertIsInstance(await departed.peer.client.to_device(mac), ToDeviceResponse)
            fixture.server.hidden_devices.add((departed.identity.user_id,
                                               departed.identity.device_id))
            fixture.server.members[departed.identity.user_id] = "leave"
            before = len(fixture.server.verification_records)

            async with onboard_process(
                fixture.arguments(resume=True, trust_mode="sas"), fixture.environment(),
            ) as resumed:
                remote = await fixture.comparison(resumed, sibling)
                try:
                    resumed.send("yes\n")
                    self.assertEqual(await resumed.finish(), 0)
                    await remote
                finally:
                    remote.cancel()
                    await asyncio.gather(remote, return_exceptions=True)
                fixture.assert_private_output(resumed)
                self.assertNotIn(departed.identity.user_id, resumed.output)
                self.assertTrue(sibling.completed.is_set())
                self.assertEqual(
                    [record.recipient
                     for record in list(fixture.server.verification_records)[before:]
                     if record.sender == (retained.user_id, retained.device_id)
                      and record.event_type == "m.key.verification.request"],
                    [(sibling.identity.user_id, sibling.identity.device_id)],
                )

            ready = read_matrix_credentials(fixture.credentials)
            self.assertEqual(ready.schema_version, 1)
            self.assertTrue(ready.model_dump(exclude={"phase"})
                            == retained.model_dump(exclude={"phase"}))
            self.assertEqual(fixture.server.login_count, 1)
            self.assertEqual(fixture.server.login_attempt_count, 1)
            self.assertEqual((fixture.crypto / "crypto.db").stat().st_ino, store_inode)
            with open_matrix_state(ready.connection(), fixture.crypto) as state:
                self.assertEqual(state.identity, identity)
                store = state.attach_store()
                self.assertIsNone(store.read_pin(departed.identity.user_id,
                                                 departed.identity.device_id))
                pin = store.read_pin(sibling.identity.user_id, sibling.identity.device_id)
                self.assertIsNotNone(pin)
                assert pin is not None
                self.assertFalse(pin.revoked)
                device = store.load_device_keys()[sibling.identity.user_id][
                    sibling.identity.device_id
                ]
                self.assertTrue(store.is_device_verified(device))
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

    async def test_discards_modern_events_when_queued_before_peer_selection(self) -> None:
        """Given stale controls; When no peer is selected; Then discard before SDK processing."""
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
                )) as refresh:
                    await client._handle_sync(response)

                refresh.assert_not_awaited()
                self.assertEqual(response.to_device_events, [])
                self.assertIsNone(client.transaction_id)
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
