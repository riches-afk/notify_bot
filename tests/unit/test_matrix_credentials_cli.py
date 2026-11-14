import os
import subprocess
import sys
from unittest.mock import patch

from relay_engine.cli import main
from tests.application.matrix_credentials_fixture import MatrixCredentialsFixture


class MatrixCredentialsCliTests(MatrixCredentialsFixture):
    def invoke(self, arguments: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "relay_engine", *arguments],
            env={**self.ambient(), "PYTHONPATH": "src"},
            capture_output=True, text=True, check=False, timeout=15,
        )

    def test_exposes_flag_when_run_help_is_requested(self) -> None:
        """Given the real CLI; When run help is requested; Then expose the credential file flag."""
        result = self.invoke(("run", "--help"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--matrix-credentials FILE", result.stdout)

    def test_rejects_flag_when_command_is_not_run(self) -> None:
        """Given non-run commands; When overlay flag is supplied; Then reject it as usage."""
        commands = (("config", "check"), ("status",), ("health",), ("queue", "list"),
                    ("dlq", "list"), ("dlq", "show", "unknown"), ("db", "migrate"),
                    ("matrix", "inspect", "--client-id", "matrix-client"))
        for command in commands:
            with self.subTest(command=command):
                result = self.invoke((*command, "-c", "unused.json", "--matrix-credentials", "x"))

                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("unrecognized arguments", result.stderr)

    def test_fails_safely_when_run_credentials_file_is_missing(self) -> None:
        """Given missing credentials; When real run is invoked; Then fail safely, not usage."""
        self.write_config()

        result = self.invoke(("run", "-c", str(self.config_path),
                              "--matrix-credentials", str(self.path)))

        self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
        for forbidden in (str(self.path), str(self.config_path), "Traceback",
                          *self.expected.values()):
            self.assertNotIn(forbidden, result.stderr)
        self.assertFalse((self.root / "inbox.db").exists())

    def test_forwards_path_when_run_credentials_flag_is_supplied(self) -> None:
        """Given a run-only credential path; When dispatching; Then pass the Path to bootstrap."""
        self.write_config()
        with patch("relay_engine.bootstrap.run") as run:
            result = main(("run", "-c", str(self.config_path),
                           "--matrix-credentials", str(self.path)))

        self.assertEqual(result, 0)
        run.assert_called_once_with(self.config_path, matrix_credentials=self.path)

    def test_stays_cold_when_inspection_has_no_credentials_or_secrets(self) -> None:
        """Given migrated inbox without secrets; When cold commands run; Then ignore credentials."""
        self.write_config()
        from relay_engine.infrastructure.sqlite_connection import SqliteSettings
        from relay_engine.infrastructure.sqlite_inbox import open_inbox

        async def prepare() -> None:
            async with open_inbox(SqliteSettings(self.root / "inbox.db")):
                pass

        import asyncio

        asyncio.run(prepare())
        commands = (("status",), ("health",), ("queue", "list"), ("dlq", "list"),
                    ("dlq", "show", "unknown"))
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("relay_engine.infrastructure.matrix_onboarding_files.read_matrix_credentials",
                  side_effect=AssertionError("credential read")) as reader,
            patch("relay_engine.infrastructure.secrets.SecretResolver.get",
                  side_effect=AssertionError("secret read")),
            patch("relay_engine.infrastructure.registry.Registry.discover",
                  side_effect=AssertionError("plugin discovery")),
            patch.dict(sys.modules, {"nio": None}),
        ):
            for command in commands:
                with self.subTest(command=command):
                    result = main((*command, "-c", str(self.config_path)))

                    self.assertEqual(result,
                                     1 if command[0] == "health" or "show" in command else 0)
        reader.assert_not_called()
