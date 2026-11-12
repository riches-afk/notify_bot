import os
import subprocess
import sys
from unittest import TestCase

LAUNCH = """
import runpy
import sys
for name in ('nio', 'apprise', 'vodozemac', 'peewee'):
    sys.modules[name] = None
runpy.run_module('relay_engine', run_name='__main__')
"""


class MatrixOperatorCliTests(TestCase):
    def invoke(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", LAUNCH, *arguments],
            env={**os.environ, "PYTHONPATH": "src"}, capture_output=True,
            text=True, timeout=10, check=False,
        )

    def test_keeps_imports_cold_when_help_is_requested(self) -> None:
        """Given blocked SDK imports; When requesting every Matrix help; Then return usage 0."""
        for command in ((), ("matrix",), ("matrix", "provision"), ("matrix", "inspect"),
                        ("matrix", "devices"), ("matrix", "trust"), ("matrix", "untrust")):
            with self.subTest(command=command):
                result = self.invoke(*command, "--help")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage:", result.stdout)

    def test_rejects_usage_when_required_operator_arguments_are_missing(self) -> None:
        """Given missing flags or legacy unknown flags; When parsing; Then exit 2 before SDK."""
        for arguments in (
            ("matrix",), ("matrix", "provision"),
            ("matrix", "provision", "-c", "PATH", "--client-id", "ID"),
            ("matrix", "trust", "-c", "PATH", "--client-id", "ID", "--target-id", "ID",
             "--user-id", "USER", "--device-id", "DEV", "--ed25519", "ED"),
            ("matrix", "inspect", "-c", "PATH", "--client-id", "ID", "--resume"),
            ("matrix", "untrust", "-c", "PATH", "--client-id", "ID", "--yes"),
            ("status", "-c", "PATH", "--resume"),
        ):
            with self.subTest(arguments=arguments):
                result = self.invoke(*arguments)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
