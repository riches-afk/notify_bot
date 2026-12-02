from unittest import IsolatedAsyncioTestCase

from relay_engine.infrastructure.config_schema import ClientConfig, TargetConfig
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_process import onboard_process


class MatrixOnboardSelectionCliTests(IsolatedAsyncioTestCase):
    async def test_registers_named_target_when_it_does_not_already_exist(self) -> None:
        """Given a fresh profile; When naming a new target; Then register it after Ready."""
        async with (
            onboard_scenario(peers=1) as fixture,
            onboard_process(
                ("matrix", "login", "-c", str(fixture.config_path),
                 "--target-id", "custom-room", "--trust-mode", "tofu"), fixture.environment(),
            ) as child,
        ):
            await fixture.login(child)
            self.assertEqual(await child.finish(), 0)
            ready = read_matrix_credentials(fixture.credentials)
            self.assertEqual((ready.client_id, ready.target_id),
                             (child.client_id, "custom-room"))
            self.assertEqual(fixture.config.targets[0].id, "custom-room")
            self.assertNotIn("Target ID: ", child.output)
            fixture.assert_private_output(child)
            fixture.assert_passive()

    async def test_adds_fresh_identity_when_other_targets_are_already_registered(self) -> None:
        """Given other bindings; When logging in; Then allocate a new ID and retain siblings."""
        async with onboard_scenario(peers=1) as fixture:
            config = fixture.config.model_copy(update={
                "clients": (ClientConfig(id="7", plugin="matrix_e2ee"),
                            ClientConfig(id="8", plugin="matrix_e2ee")),
                "targets": (TargetConfig(id="first-room", client_id="7",
                                         destination={"url_env": "FIRST"}),
                            TargetConfig(id="second-room", client_id="8",
                                         destination={"url_env": "SECOND"})),
            })
            fixture.config_path.write_text(config.model_dump_json(), encoding="utf-8")
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                await fixture.login(child)
                self.assertEqual(await child.finish(), 0)
                ready = read_matrix_credentials(fixture.credentials)
                self.assertNotIn(ready.client_id, ("7", "8"))
                self.assertEqual(fixture.config.clients[:-1], config.clients)
                self.assertEqual(fixture.config.targets[:-1], config.targets)
                self.assertEqual((ready.client_id, ready.target_id), (child.client_id, "room"))
                self.assertTrue((fixture.crypto / "crypto.db").is_file())
                self.assertFalse((fixture.layout.base_path / "crypto" / "7").exists())
                self.assertFalse((fixture.layout.base_path / "crypto" / "8").exists())
                self.assertNotIn("Target ID: ", child.output)
                fixture.assert_private_output(child)
                fixture.assert_passive()

    async def test_refuses_target_conflict_when_another_client_owns_the_name(self) -> None:
        """Given an occupied name; When login requests it; Then refuse before authentication."""
        async with onboard_scenario(peers=0) as fixture:
            config = fixture.config.model_copy(update={
                "clients": (ClientConfig(id="notices", plugin="apprise"),),
                "targets": (TargetConfig(id="room", client_id="notices",
                                         destination={"url_env": "OTHER"}),),
            })
            fixture.config_path.write_text(config.model_dump_json(), encoding="utf-8")
            before = fixture.config_path.read_bytes()
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                self.assertEqual(await child.finish(), 1)
                self.assertFalse(fixture.credential_files)
                self.assertFalse(tuple((fixture.layout.base_path / "crypto").iterdir()))
                self.assertEqual(fixture.server.request_count, 0)
                self.assertEqual(fixture.config_path.read_bytes(), before)
                self.assertIn('"category": "yaml"', child.output)
