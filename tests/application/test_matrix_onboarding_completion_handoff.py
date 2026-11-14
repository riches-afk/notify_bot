from unittest import IsolatedAsyncioTestCase

from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_flows import complete_native, interrupted_resume
from tests.manual.matrix_onboard_handoff import engine_handoff


class MatrixOnboardingHandoffTests(IsolatedAsyncioTestCase):
    async def test_decrypts_engine_send_when_actual_script_is_ready(self) -> None:
        """Given actual script ready; When separately sending via engine factory; Then decrypt."""
        async with onboard_scenario() as fixture:
            await complete_native(fixture, fixture.peers)

            digest = await engine_handoff(fixture)

            self.assertEqual(len(digest), 64)
            self.assertEqual(fixture.server.login_count, 1)
            self.assertFalse((fixture.root / "inbox.db").exists())

    async def test_reuses_completed_sibling_when_interrupted_actual_script_is_resumed(self) -> None:
        """Given one trusted sibling and an interrupted prompt; When resumed; Then same identity."""
        async with onboard_scenario(peers=2) as fixture:
            ready = await interrupted_resume(fixture)

            digest = await engine_handoff(fixture)

            self.assertEqual(ready.device_id, "ONBOARD1")
            self.assertEqual(len(digest), 64)
            self.assertEqual(fixture.server.login_count, 1)
