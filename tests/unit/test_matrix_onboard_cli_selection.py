from unittest import IsolatedAsyncioTestCase

from relay_engine.infrastructure.config_schema import ClientConfig, TargetConfig
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_process import onboard_process


class MatrixOnboardSelectionCliTests(IsolatedAsyncioTestCase):
    async def test_refuses_explicit_selection_when_target_is_not_configured(self) -> None:
        """Given a missing target; When selected explicitly; Then no onboarding state or HTTP."""
        async with (
            onboard_scenario(peers=0) as fixture,
            onboard_process(
                (*fixture.arguments(), "--target-id", "missing"), fixture.environment(),
            ) as child,
        ):
            self.assertEqual(await child.finish(), 1)
            self.assertFalse(fixture.credentials.exists())
            self.assertEqual(fixture.server.request_count, 0)
            self.assertFalse((fixture.root / ".credentials.json.onboarding.lock").exists())

    async def test_derives_client_when_multiple_targets_are_chosen_before_loop(self) -> None:
        """Given multiple targets; When choosing exactly one; Then its client drives onboarding."""
        async with onboard_scenario(peers=0) as fixture:
            second = ClientConfig(id="second-matrix", plugin="matrix_e2ee", options={
                "crypto_store_path": str(fixture.root / "second-crypto"),
            })
            config = fixture.config.model_copy(update={
                "clients": (*fixture.config.clients, second),
                "targets": (*fixture.config.targets, TargetConfig(
                    id="second-room", client_id="second-matrix", destination={"url_env": "SECOND"},
                )),
            })
            fixture.config_path.write_text(config.model_dump_json(), encoding="utf-8")
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                await child.expect(b"Target ID: ")
                child.send("second-room\n")
                await fixture.login(child)
                self.assertEqual(await child.finish(), 0)
                ready = read_matrix_credentials(fixture.credentials)
                self.assertEqual((ready.client_id, ready.target_id),
                                 ("second-matrix", "second-room"))
                self.assertFalse(fixture.crypto.exists())
                self.assertTrue((fixture.root / "second-crypto" / "crypto.db").exists())
                fixture.assert_private_output(child)
                fixture.assert_passive()

    async def test_refuses_multiple_choice_when_answer_is_not_an_exact_candidate(self) -> None:
        """Given multiple targets; When selecting an unknown ID; Then fail before file ownership."""
        async with onboard_scenario(peers=0) as fixture:
            config = fixture.config.model_copy(update={"targets": (
                *fixture.config.targets,
                TargetConfig(id="other", client_id="matrix", destination={"url_env": "OTHER"}),
            )})
            fixture.config_path.write_text(config.model_dump_json(), encoding="utf-8")
            async with onboard_process(fixture.arguments(), fixture.environment()) as child:
                await child.expect(b"Target ID: ")
                child.send("1\n")
                self.assertEqual(await child.finish(), 1)
                self.assertFalse(fixture.credentials.exists())
                self.assertFalse((fixture.root / ".credentials.json.onboarding.lock").exists())
                self.assertEqual(fixture.server.request_count, 0)
