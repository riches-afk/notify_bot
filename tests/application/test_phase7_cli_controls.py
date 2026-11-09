import os
from pathlib import Path
from unittest import IsolatedAsyncioTestCase

from tests.manual.cli_process import ChildLimits, python_child
from tests.manual.entry_point_fixture import source_entry_point
from tests.manual.phase7_control_dlq import dlq_privacy_control
from tests.manual.phase7_control_io import BODY_CANARY, scan_private_output
from tests.manual.phase7_control_recovery import crash_backup_control
from tests.manual.phase7_control_shutdown import repeated_signals_control

ROOT = Path(__file__).resolve().parents[2]
RELAY_PATH = Path(os.environ.get("PHASE7_RELAY_PATH", str(ROOT / "src"))).resolve()


class Phase7CliControlTests(IsolatedAsyncioTestCase):
    async def test_requeues_only_failed_targets_when_real_sdk_returns_false(self) -> None:
        """Given mixed targets/private inputs; When CLI requeues; Then preserve siblings/privacy."""
        report = await dlq_privacy_control(RELAY_PATH)

        self.assertEqual((report.events, report.succeeded, report.distinct_receipts), (2, 4, 2))
        self.assertEqual((report.first_attempts, report.second_attempts), (2, 4))
        self.assertEqual(report.exit_codes, (0, 0))
        self.assertEqual(report.intentional_kills, 0)

    async def test_preserves_ids_when_killed_cli_and_online_backup_restart(self) -> None:
        """Given a live backup/abandoned send; When CLI restarts both DBs; Then recover same IDs."""
        report = await crash_backup_control(RELAY_PATH)

        self.assertEqual((report.events, report.succeeded, report.distinct_receipts), (2, 4, 2))
        self.assertEqual((report.first_attempts, report.second_attempts), (2, 5))
        self.assertEqual(report.exit_codes, (-9, 0, 0))
        self.assertEqual(report.intentional_kills, 1)

    async def test_retains_owner_when_repeated_signals_exceed_shared_grace(self) -> None:
        """Given gated SDK response; When TERM/INT exceed grace; Then drain before owner release."""
        report = await repeated_signals_control(RELAY_PATH)

        self.assertEqual(report.events, 2)
        self.assertEqual(report.distinct_receipts, 2)
        self.assertEqual(report.exit_codes, (0,))
        self.assertEqual(report.signals_sent, 2)
        self.assertEqual(report.intentional_kills, 0)

    async def test_rejects_private_output_when_marker_crosses_spool_read_boundary(self) -> None:
        """Given a cross-chunk canary in either spool; When scanned; Then reject the leak."""
        for descriptor in (1, 2):
            with self.subTest(descriptor=descriptor), source_entry_point() as entry:
                code = f"import os; os.write({descriptor}, b'x'*4090 + {BODY_CANARY.encode()!r})"
                async with python_child(
                    ("-c", code), cwd=entry.path, environment=entry.environment(RELAY_PATH),
                    limits=ChildLimits(deadline_seconds=10),
                ) as child:
                    self.assertEqual(await child.wait(), 0)

                    with self.assertRaisesRegex(AssertionError, "private CLI output"):
                        scan_private_output(child, (BODY_CANARY,))
