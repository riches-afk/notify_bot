import asyncio
import signal
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.matrix_onboarding import MatrixVerifying
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_onboarding_state
from relay_engine.infrastructure.matrix_sas_api import KeyVerificationStart, ToDeviceEvent
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_process import onboard_process
from tests.manual.matrix_state import MatrixFault


class MatrixOnboardCliInitiationTests(IsolatedAsyncioTestCase):
    async def test_sends_exact_peer_start_when_peer_never_initiates_or_responds(self) -> None:
        """Given one idle native peer; When the real CLI logs in; Then it sends the first Start."""
        async with onboard_scenario(peers=1) as fixture:
            peer = fixture.peers[0]
            expected_peer = peer.identity.user_id, peer.identity.device_id
            fault = MatrixFault(hold=True)
            fixture.server.onboarding_faults["verification"] = fault

            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                try:
                    await fixture.login(child)
                    try:
                        async with asyncio.timeout(5):
                            await fault.entered.wait()
                    except TimeoutError as error:
                        error.add_note(
                            "Timed out waiting for the CLI's first SAS Start without peer traffic; "
                            f"verification records: {len(fixture.server.verification_records)}"
                        )
                        raise

                    retained = read_matrix_onboarding_state(fixture.credentials)
                    assert isinstance(retained, MatrixVerifying)
                    sender = retained.user_id, retained.device_id
                    self.assertEqual(retained.user_id, fixture.server.account("sender").user_id)
                    self.assertNotEqual(sender, expected_peer)
                    self.assertEqual(fixture.server.login_count, 1)
                    self.assertIsNone(child.process.returncode)
                    self.assertFalse(fault.finished.is_set())
                    self.assertEqual(
                        [(record.event_type, record.sender, record.recipient)
                         for record in fixture.server.verification_records],
                        [("m.key.verification.start", sender, expected_peer)],
                    )
                    record = fixture.server.verification_records[0]
                    self.assertTrue(record.transaction_id)
                    self.assertEqual(len(fixture.server.to_device), 1)
                    queued = fixture.server.to_device[0]
                    self.assertEqual(queued.recipient, expected_peer)
                    native = ToDeviceEvent.parse_event(queued.event.model_dump(exclude_none=True))
                    assert isinstance(native, KeyVerificationStart)
                    self.assertEqual(
                        (native.sender, native.from_device, native.transaction_id),
                        (*sender, record.transaction_id),
                    )
                    self.assertFalse(peer.peer.client.key_verifications)
                    self.assertFalse((fixture.root / "inbox.db").exists())
                    self.assertEqual(fixture.server.timeline_count, 0)
                    self.assertEqual(peer.peer.room_key_count, 0)
                    self.assertFalse(any(
                        record.kind in {"claim", "room_send", "plaintext_room", "unknown"}
                        for record in fixture.server.records
                    ))
                finally:
                    fault.release.set()
                    child.interrupt(signal.SIGTERM)
                    self.assertEqual(await child.finish(), 1)

            retained = read_matrix_onboarding_state(fixture.credentials)
            assert isinstance(retained, MatrixVerifying)
            with open_matrix_state(retained.connection(), fixture.crypto) as state:
                store = state.attach_store()
                self.assertIsNone(store.read_pin(*expected_peer))
                device = store.load_device_keys()[peer.identity.user_id][peer.identity.device_id]
                self.assertFalse(device.verified)
