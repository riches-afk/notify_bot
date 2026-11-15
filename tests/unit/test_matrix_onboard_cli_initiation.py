import asyncio
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.matrix_onboarding import MatrixProvisioning
from relay_engine.infrastructure.matrix_onboarding_files import (
    read_matrix_credentials,
    read_matrix_onboarding_state,
)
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
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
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
