from unittest import IsolatedAsyncioTestCase

from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_flows import legacy_conversion


class MatrixOnboardCliMigrationTests(IsolatedAsyncioTestCase):
    async def test_converts_retained_legacy_when_resume_and_migration_are_explicit(self) -> None:
        """Given legacy ready without roster; When explicitly converting in the PTY; Then v2."""
        async with onboard_scenario() as fixture:
            ready = await legacy_conversion(fixture)

            self.assertEqual(ready.schema_version, 2)
            self.assertEqual(fixture.server.login_count, 1)
            fixture.assert_passive()
