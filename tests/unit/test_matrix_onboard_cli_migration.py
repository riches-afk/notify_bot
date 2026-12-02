from unittest import IsolatedAsyncioTestCase

from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_flows import reject_mode_conversion


class MatrixOnboardCliMigrationTests(IsolatedAsyncioTestCase):
    async def test_preserves_sas_identity_when_another_trust_mode_is_requested(self) -> None:
        """Given SAS Ready; When TOFU resume is requested; Then reject the mode change."""
        async with onboard_scenario() as fixture:
            ready = await reject_mode_conversion(fixture)

            self.assertEqual(ready.schema_version, 1)
            self.assertEqual(fixture.server.login_count, 1)
            fixture.assert_passive()
