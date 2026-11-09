import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from tests.manual.cli_process import ChildLimits, python_child
from tests.manual.entry_point_fixture import source_entry_point
from tests.manual.phase7_acceptance import acceptance_evidence
from tests.manual.phase7_acceptance_models import (
    AcceptanceFailure,
    AcceptanceOptions,
    AcceptanceReport,
    OriginReceipt,
)
from tests.manual.phase7_acceptance_origins import read_origin_receipts
from tests.manual.phase7_acceptance_reconcile import reconcile

ROOT = Path(__file__).resolve().parents[2]
RELAY_PATH = Path(os.environ.get("PHASE7_RELAY_PATH", str(ROOT / "src"))).resolve()


class Phase7CliLoopbackTests(IsolatedAsyncioTestCase):
    def options(self) -> AcceptanceOptions:
        return AcceptanceOptions(
            relay_path=RELAY_PATH, events_per_source=2, first_per_source=1,
            deadline_seconds=30,
        )

    async def test_delivers_exact_identities_when_real_cli_runs_two_stages(self) -> None:
        """Given two TLS Sources/targets; When real CLI drains stages; Then reconcile all IDs."""
        async with acceptance_evidence(self.options()) as evidence:
            report = evidence.report

        self.assertEqual((report.first.events, report.first.deliveries), (2, 4))
        self.assertEqual((report.final.events, report.final.deliveries), (4, 8))
        self.assertEqual((report.final.receipts, report.final.wire_attempts), (4, 8))
        self.assertEqual(report.final.delivery_digest, report.final.receipt_digest)
        self.assertEqual((report.returncode, report.signals_sent), (0, 1))
        self.assertFalse(report.forced_kill or report.deadline_expired or report.unexpected_exit)
        self.assertFalse(report.cold_healthy)
        self.assertGreater(report.origins.module_count, 10)
        self.assertEqual(report.origins.pid, report.rss_final.pid)
        self.assertGreaterEqual(report.origins.module_count, report.created_origins.module_count)
        self.assertEqual(tuple(item.source_id for item in report.sources), ("feed", "stream"))
        self.assertTrue(all(item.last_success_at_ms is not None for item in report.sources))

    async def test_emits_small_report_when_runner_command_selects_relay_root(self) -> None:
        """Given small flags; When the runner command executes; Then report actual CLI evidence."""
        with source_entry_point() as entry:
            async with python_child(
                ("-m", "tests.manual.phase7_acceptance", "--relay-path", str(RELAY_PATH),
                 "--events-per-source", "2", "--first-per-source", "1",
                 "--deadline-seconds", "30"),
                cwd=entry.path, environment=entry.environment(RELAY_PATH),
                limits=ChildLimits(deadline_seconds=40),
            ) as child:
                result = await child.wait()

                self.assertEqual(result, 0, child.tail())
                report = AcceptanceReport.model_validate_json(child.tail().stdout)
                self.assertEqual((report.scope, report.final.deliveries), ("small", 8))
                self.assertEqual(child.tail().stderr, b"")
                self.assertNotIn(str(RELAY_PATH).encode(), child.tail().stdout)

    async def test_rejects_ledger_corruption_when_distinct_counts_still_match(self) -> None:
        """Given real sends; When one receipt changes; Then equal counts cannot mask corruption."""
        async with acceptance_evidence(self.options()) as evidence:
            with closing(sqlite3.connect(evidence.receipts)) as connection, connection:
                connection.execute(
                    "UPDATE receipts SET receipt='http-04999' "
                    "WHERE receipt='http-00000'",
                )
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*),SUM(attempts),COUNT(DISTINCT receipt) FROM receipts",
                ).fetchone(), (8, 8, 4))

            with self.assertRaises(AcceptanceFailure) as raised:
                reconcile(evidence.database, evidence.receipts, 2)

            self.assertEqual(raised.exception.code, "receipt_identity")

    async def test_rejects_count_corruption_when_successful_delivery_is_removed(self) -> None:
        """Given completed real CLI state; When a delivery is removed; Then durable audit fails."""
        async with acceptance_evidence(self.options()) as evidence:
            with closing(sqlite3.connect(evidence.database)) as connection, connection:
                connection.execute(
                    "DELETE FROM deliveries WHERE id=(SELECT id FROM deliveries LIMIT 1)",
                )

            with self.assertRaises(AcceptanceFailure) as raised:
                reconcile(evidence.database, evidence.receipts, 2)

            self.assertEqual(raised.exception.code, "durable_counts")

    async def test_rejects_wrong_origin_when_child_audits_selected_root(self) -> None:
        """Given fresh child imports; When the selected root is wrong; Then origin guard fails."""
        with source_entry_point() as entry:
            code = (
                "import relay_engine; from pathlib import Path; "
                "from tests.manual.process_rss import audit_relay_origins; "
                "audit_relay_origins(Path.cwd())"
            )
            async with python_child(
                ("-c", code), cwd=entry.path, environment=entry.environment(RELAY_PATH),
                limits=ChildLimits(deadline_seconds=10),
            ) as child:
                result = await child.wait()

                self.assertNotEqual(result, 0)
                self.assertIn(b"relay module outside selected import root", child.tail().stderr)

    async def test_requires_pass_receipt_when_atexit_origin_audit_fails(self) -> None:
        """Given a valid creation audit; When a late import escapes; Then reject the final audit."""
        with source_entry_point() as entry, TemporaryDirectory() as directory:
            receipt = Path(directory) / "origins.json"
            environment = entry.environment(RELAY_PATH)
            environment.update(
                PHASE7_ORIGIN_RECEIPT=str(receipt), PHASE7_RELAY_PATH=str(RELAY_PATH),
            )
            code = (
                "import os,sys,types,relay_engine; "
                "from tests.manual.phase7_acceptance_origins import register_origin_receipt; "
                "register_origin_receipt(os.environ); "
                "late=types.ModuleType('relay_engine.bad_origin'); "
                "late.__file__=os.path.join(os.getcwd(),'outside.py'); "
                "sys.modules[late.__name__]=late"
            )
            async with python_child(
                ("-c", code), cwd=entry.path, environment=environment,
                limits=ChildLimits(deadline_seconds=10),
            ) as child:
                result = await child.wait()

            self.assertEqual(result, 0)
            self.assertEqual(OriginReceipt.model_validate_json(
                receipt.with_suffix(".created.json").read_bytes(),
            ).result, "PASS")
            self.assertEqual(OriginReceipt.model_validate_json(receipt.read_bytes()).result, "FAIL")
            with self.assertRaises(AcceptanceFailure) as raised:
                read_origin_receipts(receipt, RELAY_PATH, child.pid)
            self.assertEqual(raised.exception.code, "origin_receipt")
