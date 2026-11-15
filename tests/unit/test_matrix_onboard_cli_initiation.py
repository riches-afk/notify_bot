import asyncio
import signal
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.matrix_onboarding import MatrixProvisioning, MatrixVerifying
from relay_engine.infrastructure.matrix_onboarding_control import MatrixVerificationRequest
from relay_engine.infrastructure.matrix_onboarding_files import (
    read_matrix_credentials,
    read_matrix_onboarding_state,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_process import onboard_process
from tests.manual.matrix_state import MatrixFault, QueuedEvent
from tests.manual.matrix_wire import WireEvent


class MatrixOnboardCliInitiationTests(IsolatedAsyncioTestCase):
    async def test_ignores_unsolicited_verification_when_full_room_is_observed(self) -> None:
        """Given stale peer traffic; When TOFU observes the room; Then no SAS or trust callback."""
        async with onboard_scenario() as fixture:
            fault = MatrixFault(hold=True)
            fixture.server.faults["sync"] = fault
            peer = fixture.peers[0].identity
            async with onboard_process(
                fixture.arguments(trust_mode="tofu"), fixture.environment(),
            ) as child:
                await fixture.login(child)
                async with asyncio.timeout(5):
                    await fault.entered.wait()
                retained = read_matrix_onboarding_state(fixture.credentials)
                assert isinstance(retained, MatrixProvisioning)
                for suffix in ("start", "request", "ready", "done", "mac"):
                    fixture.server.to_device.append(QueuedEvent(
                        fixture.server.advance(), WireEvent(
                            type="m.key.verification." + suffix, sender=peer.user_id,
                            content={
                                "transaction_id": "stale", "from_device": peer.device_id,
                                "method": "m.sas.v1", "methods": ["m.sas.v1"],
                                "key_agreement_protocols": ["curve25519-hkdf-sha256"],
                                "hashes": ["sha256"],
                                "message_authentication_codes": ["hkdf-hmac-sha256"],
                                "short_authentication_string": ["emoji"],
                                "mac": {}, "keys": "stale",
                            },
                        ), (retained.user_id, retained.device_id),
                    ))
                fault.release.set()
                self.assertEqual(await child.finish(), 0)
                ready = read_matrix_credentials(fixture.credentials)
                self.assertEqual(ready.connection(), retained.connection())
                fixture.assert_private_output(child)
                fixture.assert_passive()

    async def test_sends_exact_peer_request_when_peer_never_initiates_or_responds(self) -> None:
        """Given idle native peer; When the real CLI logs in; Then first send is a Request."""
        async with onboard_scenario(peers=1) as fixture:
            peer = fixture.peers[0]
            expected_peer = peer.identity.user_id, peer.identity.device_id
            fault = MatrixFault(hold=True)
            fixture.server.onboarding_faults["verification"] = fault

            async with onboard_process(
                fixture.arguments(trust_mode="sas"), fixture.environment(),
            ) as child:
                try:
                    await fixture.login(child)
                    try:
                        async with asyncio.timeout(5):
                            await fault.entered.wait()
                    except TimeoutError as error:
                        error.add_note(
                            "Timed out waiting for the CLI's first Request without peer traffic; "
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
                        [("m.key.verification.request", sender, expected_peer)],
                    )
                    record = fixture.server.verification_records[0]
                    self.assertTrue(record.transaction_id)
                    self.assertEqual(len(fixture.server.to_device), 1)
                    queued = fixture.server.to_device[0]
                    self.assertEqual(queued.recipient, expected_peer)
                    native = MatrixVerificationRequest.model_validate(queued.event.content)
                    self.assertEqual(
                        (queued.event.sender, native.from_device, native.transaction_id),
                        (*sender, record.transaction_id),
                    )
                    self.assertEqual(native.methods, ["m.sas.v1"])
                    self.assertGreater(native.timestamp, 0)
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
            self.assertEqual(retained.schema_version, 1)
            with open_matrix_state(retained.connection(), fixture.crypto) as state:
                store = state.attach_store()
                self.assertIsNone(store.read_pin(*expected_peer))
                device = store.load_device_keys()[peer.identity.user_id][peer.identity.device_id]
                self.assertFalse(device.verified)
