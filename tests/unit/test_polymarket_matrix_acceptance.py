import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import TestCase

from tests.manual.polymarket_matrix_data import DETAIL_CANARY

ROOT = Path(__file__).resolve().parents[2]


class PolymarketMatrixAcceptanceTests(TestCase):
    def invoke(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "tests.manual.polymarket_matrix_acceptance", *arguments],
            cwd=ROOT, env={**os.environ, "PYTHONPATH": "src:."},
            capture_output=True, text=True, timeout=110, check=False,
        )

    def test_reconciles_pipeline_when_cli_runs_restart_retry_and_dlq_recovery(self) -> None:
        """Given isolated providers; When running real CLI acceptance; Then reconcile all phases."""
        relay_path = os.environ.get("PHASE7_RELAY_PATH", "src")

        result = self.invoke("--relay-path", relay_path, "--deadline-seconds", "90")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["result"], "PASS")
        self.assertEqual(report["scope"], "loopback_small")
        self.assertEqual(report["counts"]["events"], 4)
        self.assertEqual(report["counts"]["deliveries"], 4)
        self.assertEqual(report["counts"]["attempts"], 6)
        self.assertEqual(report["counts"]["decrypted"], 4)
        self.assertEqual(report["counts"]["room_requests"], 5)
        self.assertEqual(report["counts"]["room_events"], 4)
        self.assertEqual(report["counts"]["dlq_requeued"], 1)
        self.assertTrue({
            "first_delayed_tick", "ten_parent_digest", "optional_detail_title_fallback",
            "metadata_suppressed",
            "stable_ids_suppressed", "restart_suppressed", "ordered_membership_change",
            "a_b_a_revision", "source_failure_preserves_checkpoint", "historical_snapshot",
            "ack_loss_unknown_retry", "stable_room_fresh_share_transactions",
            "untrusted_device_dlq", "explicit_trust_requeue", "old_dlq_noop",
            "independent_olm_decryption", "private_output", "clean_shutdown", "artifact_origins",
        }.issubset(report["checks"]))
        self.assertEqual([child["exit_code"] for child in report["daemons"]], [0, 0])
        self.assertEqual([child["signals_sent"] for child in report["daemons"]], [1, 1])
        self.assertTrue(all(child["created"]["module_count"] > 0 for child in report["origins"]))
        self.assertNotIn("https://", result.stdout + result.stderr)
        self.assertNotIn("fixture:", result.stdout + result.stderr)
        self.assertNotIn(DETAIL_CANARY, result.stdout + result.stderr)
        self.assertNotIn(str(ROOT), result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")

    def test_rejects_artifact_when_selected_root_has_no_relay_package(self) -> None:
        """Given a non-package root; When invoking; Then fail instead of importing host source."""
        result = self.invoke("--relay-path", "tests", "--deadline-seconds", "90")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {
            "result": "FAIL", "scope": "loopback_small", "code": "artifact_root",
        })
        self.assertEqual(result.stderr, "")

    def test_fails_safely_when_global_deadline_expires(self) -> None:
        """Given insufficient time; When the watchdog expires; Then fail safely, never PASS."""
        result = self.invoke("--relay-path", "src", "--deadline-seconds", "0.01")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {
            "result": "FAIL", "scope": "loopback_small", "code": "deadline",
        })
        self.assertEqual(result.stderr, "")
