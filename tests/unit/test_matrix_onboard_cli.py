import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase


class MatrixOnboardCliTests(TestCase):
    def invoke(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            (sys.executable, "-m", "relay_engine", "matrix", "login", *arguments),
            env={**os.environ, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"},
            text=True, capture_output=True, timeout=10,
        )

    def test_exits_zero_when_help_requires_no_terminal_or_config(self) -> None:
        """Given pipes and no config; When requesting login help; Then main exits successfully."""
        result = self.invoke("--help")

        self.assertEqual(result.returncode, 0)
        for option in ("--config", "--target-id", "--trust-mode"):
            self.assertIn(option, result.stdout)
        for option in ("--client-id", "--credentials", "--resume", "--migrate-tofu"):
            self.assertNotIn(option, result.stdout)

    def test_exits_usage_when_config_is_missing(self) -> None:
        """Given no config; When invoking login; Then usage fails before terminal input."""
        result = self.invoke()

        self.assertEqual(result.returncode, 2)
        self.assertIn("--config", result.stderr)

    def test_avoids_sdk_writes_network_and_terminal_when_help_is_requested(self) -> None:
        """Given forbidden side effects and no SDK; When requesting help; Then exit zero."""
        code = '''
import os
import runpy
import sys
from unittest.mock import patch

def audit(event, args):
    assert event not in {"socket.__new__", "os.mkdir", "os.rename", "os.remove"}
    if event == "open":
        assert not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)

sys.addaudithook(audit)
sys.argv = ["relayctl", "matrix", "login", "--help"]
with (
    patch("os.isatty", side_effect=AssertionError("Terminal probing is forbidden")),
    patch("shutil.get_terminal_size", side_effect=AssertionError("Width probing is forbidden")),
):
    try:
        runpy.run_module("relay_engine", run_name="__main__")
    except SystemExit as result:
        assert result.code == 0
assert "nio" not in sys.modules
assert "importlib.metadata" not in sys.modules
assert "relay_engine.infrastructure.matrix_onboarding_console" not in sys.modules
assert "relay_engine.application.matrix_onboarding_selection" not in sys.modules
'''
        result = subprocess.run(
            (sys.executable, "-S", "-c", code), text=True, capture_output=True, timeout=10,
            env={**os.environ, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"},
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_client_flag_when_only_target_selection_is_supported(self) -> None:
        """Given the obsolete client flag; When parsing; Then reject it as usage, without writes."""
        with TemporaryDirectory(prefix="matrix-onboard-help-") as directory:
            credentials = Path(directory) / "private" / "credentials.json"

            result = self.invoke("-c", "missing", "--credentials", str(credentials),
                                 "--client-id", "7")

            self.assertEqual(result.returncode, 2)
            self.assertFalse(credentials.parent.exists())

    def test_rejects_migration_when_resume_is_missing_before_any_side_effect(self) -> None:
        """Given conversion without resume; When parsing; Then exit usage before touching paths."""
        with TemporaryDirectory(prefix="matrix-onboard-migrate-") as directory:
            credentials = Path(directory) / "private" / "credentials.json"

            result = self.invoke("-c", "missing", "--credentials", str(credentials),
                                 "--migrate-tofu")

            self.assertEqual(result.returncode, 2)
            self.assertFalse(credentials.parent.exists())
