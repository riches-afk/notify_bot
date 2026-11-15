import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from relay_engine.domain.models import JsonValue

ROOT = Path(__file__).resolve().parents[2]


class CliTests(TestCase):
    def invoke(self, arguments: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "relay_engine", *arguments],
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

    def test_shows_commands_when_help_is_requested(self) -> None:
        """Given a fresh process; When requesting help; Then expose scaffold commands."""
        arguments = ("--help",)

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("config", result.stdout)
        self.assertIn("run", result.stdout)

    def test_shows_config_option_when_check_help_is_requested(self) -> None:
        """Given config check; When requesting help; Then expose the required path option."""
        arguments = ("config", "check", "--help")

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-c", result.stdout)
        self.assertIn("--config", result.stdout)

    def test_fails_explicitly_when_config_file_is_missing(self) -> None:
        """Given a missing path; When requesting validation; Then fail safely."""
        arguments = ("config", "check", "-c", "not-created.yaml")

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 1)
        self.assertIn("config", result.stderr.lower())
        self.assertEqual(result.stdout, "")

    def test_rejects_request_when_config_path_is_missing(self) -> None:
        """Given config check; When omitting its path; Then report a CLI usage error."""
        arguments = ("config", "check")

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 2)
        self.assertIn("-c", result.stderr)

    def test_rejects_config_when_path_is_a_directory(self) -> None:
        """Given a directory path; When checking config; Then fail without a traceback."""
        with TemporaryDirectory() as directory:
            arguments = ("config", "check", "--config", directory)

            result = self.invoke(arguments)

            self.assertEqual(result.returncode, 1)
            self.assertIn("config", result.stderr.lower())
            self.assertNotIn("Traceback", result.stderr)

    def test_validates_example_when_required_environment_is_present(self) -> None:
        """Given a complete example; When checking the real CLI; Then exit successfully."""
        from tests.unit.config_fixture import ENVIRONMENT

        with patch.dict(os.environ, ENVIRONMENT):
            result = self.invoke(("config", "check", "-c", "configs/relay.example.yaml"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("valid", result.stdout)

    def test_validates_polymarket_when_supported_intervals_and_dedup_are_selected(self) -> None:
        """Given supported policies; When checking the real CLI; Then accept without opening DB."""
        policies: tuple[dict[str, JsonValue], ...] = (
            {"mode": "external_id"}, {"mode": "content_window", "window_seconds": 300},
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "polymarket.yaml"
            database = Path(directory) / "unopened.db"
            for interval in (None, 1, 30, 60, 3599, 3600, 7200):
                for dedup in policies:
                    source: dict[str, JsonValue] = {
                        "id": "top10", "plugin": "polymarket_top10", "dedup": dedup,
                        "timeout_seconds": 37,
                    }
                    if interval is not None:
                        source["interval_seconds"] = interval
                    path.write_text(json.dumps({
                        "schema_version": 1, "sources": [source],
                        "storage": {"sqlite_path": str(database)},
                    }), encoding="utf-8")

                    with self.subTest(interval=interval, dedup=dedup):
                        result = self.invoke(("config", "check", "-c", str(path)))

                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertIn("valid", result.stdout)
                        self.assertFalse(database.exists())

    def test_rejects_polymarket_when_interval_dedup_or_options_are_invalid(self) -> None:
        """Given malformed source settings; When checking the real CLI; Then fail safely."""
        invalid: tuple[dict[str, JsonValue], ...] = (
            {"interval_seconds": 0}, {"interval_seconds": -1}, {"interval_seconds": 1.5},
            {"dedup": {"mode": "content_window"}}, {"options": {"verify": False}},
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "polymarket.yaml"
            for changes in invalid:
                path.write_text(json.dumps({"schema_version": 1, "sources": [{
                    "id": "top10", "plugin": "polymarket_top10", "interval_seconds": 3600,
                    **changes,
                }]}), encoding="utf-8")

                with self.subTest(changes=changes):
                    result = self.invoke(("config", "check", "-c", str(path)))

                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, "")
                    self.assertNotIn("Traceback", result.stderr)

    def test_rejects_run_when_configuration_path_is_missing(self) -> None:
        """Given unconfigured run; When starting the runtime; Then require an explicit config."""
        arguments = ("run",)

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("-c", result.stderr)
        self.assertIn("usage:", result.stderr)

    def test_rejects_command_when_it_is_unknown(self) -> None:
        """Given an unknown command; When invoking it; Then report a usage error."""
        arguments = ("unknown",)

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)
