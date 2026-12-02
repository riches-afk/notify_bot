import asyncio
import signal
from stat import S_IMODE
from unittest import IsolatedAsyncioTestCase

from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_process import onboard_process


class MatrixOnboardTofuCliTests(IsolatedAsyncioTestCase):
    async def test_trusts_initial_room_when_first_login_has_no_sas_responses(self) -> None:
        """Given an external peer and sender sibling with no prior onboarding;
        When the real PTY script receives only login and room inputs;
        Then it exits ready with durable full-room trust and no SAS or sends.
        """
        async with onboard_scenario(peers=2) as fixture:
            expected_keys = {
                (peer.identity.user_id, peer.identity.device_id): peer.peer.identity_keys
                for peer in fixture.peers
            }
            self.assertEqual(fixture.credential_files, ())
            self.assertFalse((fixture.layout.base_path / "crypto").exists())

            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                try:
                    await fixture.login(child)
                    try:
                        async with asyncio.timeout(10):
                            exit_code = await child.finish()
                    except TimeoutError:
                        self.fail(
                            "First-use full-room TOFU did not exit ready without SAS; "
                            f"verification records: {len(fixture.server.verification_records)}"
                        )
                    self.assertEqual(exit_code, 0)
                finally:
                    if child.process.returncode is None:
                        child.interrupt(signal.SIGTERM)
                        await child.finish()
                    fixture.assert_private_output(child)
                    fixture.assert_passive()

            self.assertTrue(fixture.credentials.is_file())
            self.assertEqual(S_IMODE(fixture.credentials.stat().st_mode), 0o600)
            ready = read_matrix_credentials(fixture.credentials)
            self.assertEqual(ready.user_id, fixture.server.account("sender").user_id)
            self.assertEqual(ready.room_id, fixture.server.room_id)
            self.assertEqual(fixture.server.login_count, 1)
            self.assertFalse(fixture.server.verification_records)
            self.assertFalse(fixture.server.to_device)

            with open_matrix_state(ready.connection(), fixture.crypto) as state:
                store = state.attach_store()
                devices = store.load_device_keys()
                for (user_id, device_id), keys in expected_keys.items():
                    with self.subTest(user_id=user_id, device_id=device_id):
                        self.assertNotEqual((user_id, device_id),
                                            (ready.user_id, ready.device_id))
                        pin = store.read_pin(user_id, device_id)
                        assert pin is not None, "Initial room device has no durable pin"
                        self.assertFalse(pin.revoked)
                        self.assertTrue((pin.ed25519, pin.curve25519)
                                        == (keys["ed25519"], keys["curve25519"]))
                        device = devices[user_id][device_id]
                        self.assertTrue(device.verified)
                        self.assertTrue(store.is_device_verified(device))
                self.assertIsNone(store.read_pin(ready.user_id, ready.device_id))
