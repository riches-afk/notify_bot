import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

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

    def test_fails_explicitly_when_config_check_is_requested(self) -> None:
        """Given a path; When requesting unimplemented validation; Then fail explicitly."""
        arguments = ("config", "check", "-c", "not-created.yaml")

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 1)
        self.assertIn("not implemented", result.stderr.lower())
        self.assertEqual(result.stdout, "")

    def test_rejects_request_when_config_path_is_missing(self) -> None:
        """Given config check; When omitting its path; Then report a CLI usage error."""
        arguments = ("config", "check")

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 2)
        self.assertIn("-c", result.stderr)

    def test_skips_config_io_when_path_is_a_directory(self) -> None:
        """Given a directory path; When checking config; Then fail only as unimplemented."""
        with TemporaryDirectory() as directory:
            arguments = ("config", "check", "--config", directory)

            result = self.invoke(arguments)

            self.assertEqual(result.returncode, 1)
            self.assertIn("not implemented", result.stderr.lower())
            self.assertNotIn("Traceback", result.stderr)

    def test_exits_cleanly_when_empty_runtime_runs(self) -> None:
        """Given no configured work; When starting the empty runtime; Then exit silently."""
        arguments = ("run",)

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((result.stdout, result.stderr), ("", ""))

    def test_rejects_command_when_it_is_unknown(self) -> None:
        """Given an unknown command; When invoking it; Then report a usage error."""
        arguments = ("unknown",)

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)
