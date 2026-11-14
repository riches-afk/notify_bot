from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from tests.manual.cli_process import ChildLimits, python_child
from tests.manual.entry_point_fixture import source_entry_point
from tests.manual.logging_acceptance import LoggingReport
from tests.manual.logging_checks import DebugRecord, ReportRecord, private_output
from tests.manual.logging_fixture import CURSOR_CANARY
from tests.manual.phase7_control_io import BODY_CANARY, HEADER_CANARY, JSON_RECORD, PATH_CANARY

ROOT = Path(__file__).resolve().parents[2]


class CliLoggingAcceptanceTests(IsolatedAsyncioTestCase):
    async def test_accepts_logging_when_public_runner_drives_real_tls_cli(self) -> None:
        """Given loopback TLS and sinks; When the public runner runs; Then audit real CLI logs."""
        with TemporaryDirectory() as directory, source_entry_point() as entry:
            artifacts = Path(directory) / "sanitized"
            async with python_child(
                ("-m", "tests.manual.logging_acceptance", "--relay-path", str(ROOT / "src"),
                 "--output-dir", str(artifacts)), cwd=entry.path,
                environment=entry.environment(ROOT / "src"),
                limits=ChildLimits(deadline_seconds=60, shutdown_seconds=15),
            ) as child:
                code = await child.wait()
                self.assertEqual(code, 0, child.tail())
                self.assertEqual(child.stderr_path.read_bytes(), b"")
                report = LoggingReport.model_validate_json(child.stdout_path.read_bytes())

            self.assertEqual(report.result, "PASS")
            self.assertNotEqual(*report.debug_run_ids)
            self.assertTrue(all(count > 11 for count in report.debug_records))
            self.assertEqual((report.info_debug_records, report.failure_acknowledgements), (0, 2))
            self.assertEqual((report.durable_attempts_after_resume,
                              report.wire_attempts_after_resume, report.info_deliveries), (6, 6, 4))
            self.assertEqual((report.normal_sigterm_exits, report.cold_commands), (3, 2))
            self.assertEqual(LoggingReport.model_validate_json(
                (artifacts / "summary.json").read_bytes(),
            ), report)
            self.assertEqual({path.name for path in artifacts.iterdir()}, {
                "debug-first.jsonl", "debug-resumed.jsonl", "info.jsonl", "summary.json",
            })
            for path in artifacts.iterdir():
                private_output(path.read_bytes(), (HEADER_CANARY, BODY_CANARY, PATH_CANARY,
                                                   CURSOR_CANARY, "://"))
                self.assertEqual(S_IMODE(path.stat().st_mode), 0o600)
            first = tuple(DebugRecord.model_validate_json(line)
                          for line in (artifacts / "debug-first.jsonl").read_bytes().splitlines()
                          if ReportRecord.model_validate_json(line).level == "DEBUG")
            self.assertEqual({item.run_id for item in first}, {report.debug_run_ids[0]})
            self.assertEqual(len(first), report.debug_records[0])
            self.assertTrue(any(item.stage == "processor" for item in first))

    async def test_fails_safely_when_public_runner_root_is_invalid(self) -> None:
        """Given an empty artifact root; When acceptance starts; Then emit a fixed safe failure."""
        with source_entry_point() as entry:
            async with python_child(
                ("-m", "tests.manual.logging_acceptance", "--relay-path", str(entry.path)),
                cwd=entry.path, environment=entry.environment(ROOT / "src"),
                limits=ChildLimits(deadline_seconds=10),
            ) as child:
                code = await child.wait()

                self.assertEqual(code, 1)
                self.assertEqual(JSON_RECORD.validate_json(child.stdout_path.read_bytes()), {
                    "result": "FAIL", "code": "logging_acceptance",
                })
                self.assertEqual(child.stderr_path.read_bytes(), b"")
