from pathlib import Path
from unittest import IsolatedAsyncioTestCase

from tests.manual.matrix_tofu_runtime_scenario import run_case


class MatrixTofuRuntimeCliTests(IsolatedAsyncioTestCase):
    async def test_dlqs_without_sharing_when_v2_required_baseline_is_missing(self) -> None:
        """Given v2/manual pins; When default CLI sends; Then permanent DLQ is nonfatal."""
        report = await run_case(Path("src"), baseline_present=False)

        self.assertEqual((report.open_dlq, report.shares, report.room_writes), (1, 0, 0))
        self.assertTrue(report.running_after_dlq)
        self.assertEqual(report.daemon.exit_code, 0)

    async def test_decrypts_then_dlqs_when_globally_pinned_outsider_joins(self) -> None:
        """Given a frozen roster; When a pinned outsider joins; Then reject before sharing."""
        report = await run_case(Path("src"), baseline_present=True)

        self.assertEqual((report.decrypted, report.open_dlq, report.room_writes), (1, 1, 1))
        self.assertTrue(report.running_after_dlq)
        self.assertTrue(report.identity_retained)
        self.assertEqual(report.daemon.exit_code, 0)
