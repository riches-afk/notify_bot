import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final
from unittest import TestCase

ROOT: Final = Path(__file__).resolve().parents[2]
CANARY: Final = "operations-private-canary"
MISSING_SECRETS: Final = ("OPERATIONS_MISSING_SOURCE", "OPERATIONS_MISSING_DESTINATION")
COLD_LAUNCH: Final = """
import argparse
import os
import runpy
import sys
from contextlib import ExitStack
from unittest.mock import patch

for module in ("apprise", "httpx", "websockets"):
    sys.modules[module] = None

original_parse = argparse.ArgumentParser.parse_args

def observe_parse(
    parser: argparse.ArgumentParser, args: list[str] | None = None,
    namespace: argparse.Namespace | None = None,
) -> argparse.Namespace:
    parsed = original_parse(parser, args, namespace)
    expected = os.environ.get("OPERATIONS_EXPECTED_LIMIT")
    if expected is not None:
        assert parsed.limit == int(expected), (parsed.limit, expected)
    return parsed

with ExitStack() as stack:
    stack.enter_context(patch.object(argparse.ArgumentParser, "parse_args", observe_parse))
    guards = [stack.enter_context(patch(target, side_effect=AssertionError(target)))
              for target in (
                  "relay_engine.infrastructure.registry.entry_points",
                  "relay_engine.infrastructure.registry.Registry.discover",
                  "relay_engine.infrastructure.registry.Registry.get",
                  "relay_engine.infrastructure.secrets.SecretResolver.require",
                  "relay_engine.infrastructure.secrets.SecretResolver.get",
                  "socket.getaddrinfo",
                  "socket.socket.connect",
                  "socket.socket.connect_ex",
                  "socket.socket.bind",
              )]
    try:
        sys.argv = ["relayctl", *sys.argv[1:]]
        runpy.run_module("relay_engine", run_name="__main__")
    finally:
        for guard in guards:
            guard.assert_not_called()
"""


class OperationsCliTests(TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database = self.directory / f"{CANARY}.db"
        self.backup = self.directory / f"{CANARY}-backup.db"
        self.config = self.directory / "relay.yaml"
        self.config.write_text(
            f"""schema_version: 1
storage: {{sqlite_path: '{self.database}'}}
sources:
  - id: source
    plugin: uninstalled-source
    options:
      headers: {{Authorization: '${{ENV:OPERATIONS_MISSING_SOURCE}}'}}
clients:
  - {{id: client, plugin: uninstalled-client, options: {{private: '{CANARY}'}}}}
targets:
  - id: target
    client_id: client
    destination: {{url_env: OPERATIONS_MISSING_DESTINATION}}
routes:
  - id: route
    source_ids: [source]
    processors: [{{plugin: uninstalled-processor}}]
    target_ids: [target]
""", encoding="utf-8",
        )

    def invoke(
        self, arguments: tuple[str, ...], *, expected_limit: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        environment = {key: value for key, value in os.environ.items()
                       if key not in {*MISSING_SECRETS, "OPERATIONS_EXPECTED_LIMIT"}}
        environment.update(PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1")
        if expected_limit is not None:
            environment["OPERATIONS_EXPECTED_LIMIT"] = str(expected_limit)
        return subprocess.run(
            [sys.executable, "-c", COLD_LAUNCH, *arguments],
            cwd=self.directory, env=environment,
            capture_output=True, text=True, check=False, timeout=10,
        )

    def assert_safe(self, result: subprocess.CompletedProcess[str]) -> None:
        for forbidden in ("Traceback", CANARY, *MISSING_SECRETS):
            self.assertNotIn(forbidden, result.stdout + result.stderr)

    def assert_storage_absent(self) -> None:
        for database in (self.database, self.backup):
            for suffix in ("", "-wal", "-shm"):
                self.assertFalse(Path(f"{database}{suffix}").exists())
        self.assertEqual(set(self.directory.iterdir()), {self.config})

    def test_lists_operational_commands_when_top_level_help_is_requested(self) -> None:
        """Given cold imports; When requesting help; Then expose operational command names."""
        arguments = ("--help",)

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 0, result.stderr)
        for command in ("status", "health", "queue", "db"):
            with self.subTest(command=command):
                self.assertRegex(result.stdout, rf"\b{command}\b")
        self.assert_safe(result)
        self.assert_storage_absent()

    def test_shows_usage_when_operational_command_help_is_requested(self) -> None:
        """Given cold imports; When requesting each command's help; Then exit 0 with usage."""
        commands = (("run",), ("status",), ("health",), ("queue",), ("queue", "list"),
                    ("db",), ("db", "migrate"), ("db", "backup"))
        for command in commands:
            with self.subTest(command=command):

                result = self.invoke((*command, "--help"))

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage:", result.stdout)
                self.assert_safe(result)
                self.assert_storage_absent()

    def test_requires_config_when_run_has_no_path(self) -> None:
        """Given naked run; When invoking the CLI; Then reject missing -c with usage exit 2."""
        arguments = ("run",)

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("usage:", result.stderr)
        self.assertIn("-c", result.stderr)
        self.assert_safe(result)
        self.assert_storage_absent()

    def test_fails_safely_when_run_config_is_absent(self) -> None:
        """Given an absent config; When running with -c; Then exit 1 without leaks or storage."""
        arguments = ("run", "-c", str(self.directory / f"{CANARY}.yaml"))

        result = self.invoke(arguments)

        self.assert_storage_absent()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assert_safe(result)

    def test_requires_config_when_operational_command_omits_path(self) -> None:
        """Given otherwise complete commands; When omitting -c; Then report usage exit 2."""
        commands = (("status",), ("health",), ("queue", "list"), ("db", "migrate"),
                    ("db", "backup", "--output", str(self.backup)))
        for arguments in commands:
            with self.subTest(command=arguments[:2]):

                result = self.invoke(arguments)

                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage:", result.stderr)
                self.assertIn("-c", result.stderr)
                self.assert_safe(result)
                self.assert_storage_absent()

    def test_requires_output_when_backup_config_is_supplied(self) -> None:
        """Given backup with -c; When omitting --output; Then report usage exit 2."""
        arguments = ("db", "backup", "-c", str(self.config))

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("usage:", result.stderr)
        self.assertIn("--output", result.stderr)
        self.assert_safe(result)
        self.assert_storage_absent()

    def test_requires_both_options_when_backup_has_no_arguments(self) -> None:
        """Given bare backup; When invoking it; Then require both -c and --output."""
        arguments = ("db", "backup")

        result = self.invoke(arguments)

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("usage:", result.stderr)
        for option in ("-c", "--output"):
            with self.subTest(option=option):
                self.assertIn(option, result.stderr)
        self.assert_safe(result)
        self.assert_storage_absent()

    def test_rejects_limit_when_queue_bound_is_invalid(self) -> None:
        """Given configured queue list; When its limit is invalid; Then report usage exit 2."""
        for value in ("0", "-1", "1001", "not-an-integer"):
            with self.subTest(limit=value):
                arguments = ("queue", "list", "-c", str(self.config), "--limit", value)

                result = self.invoke(arguments)

                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage:", result.stderr)
                self.assertIn("--limit", result.stderr)
                self.assert_safe(result)
                self.assert_storage_absent()

    def test_accepts_limit_when_queue_bound_is_valid(self) -> None:
        """Given no DB; When queue limit is in 1..1000; Then reach safe storage failure exit 1."""
        for value in (1, 37, 50, 1000):
            with self.subTest(limit=value):
                arguments = ("queue", "list", "-c", str(self.config), "--limit", str(value))

                result = self.invoke(arguments, expected_limit=value)

                self.assert_storage_absent()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assert_safe(result)

    def test_uses_fifty_when_queue_limit_is_omitted(self) -> None:
        """Given no DB; When queue list omits --limit; Then parse 50 and fail cold with exit 1."""
        arguments = ("queue", "list", "-c", str(self.config))

        result = self.invoke(arguments, expected_limit=50)

        self.assert_storage_absent()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assert_safe(result)

    def test_fails_cold_when_selected_database_is_absent(self) -> None:
        """Given base-only config; When inspecting/backing up no DB; Then exit 1 without I/O."""
        commands = (("status",), ("health",), ("queue", "list"),
                    ("db", "backup", "--output", str(self.backup)))
        for command in commands:
            with self.subTest(command=command[:2]):
                arguments = (*command, "-c", str(self.config))

                result = self.invoke(arguments)

                self.assert_storage_absent()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assert_safe(result)
