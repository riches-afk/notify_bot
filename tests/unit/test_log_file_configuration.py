import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from pydantic import JsonValue

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import EngineConfig
from relay_engine.infrastructure.registry import builtin_registry
from tests.unit.cli_diagnostics_fixture import expected_diagnostic
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.phase2_snapshot_fixture import PHASE2_CONFIG_HASH, PHASE2_RULES_JSON

ROOT = Path(__file__).resolve().parents[2]


class LogFileConfigurationTests(TestCase):
    def test_preserves_serialization_when_log_file_is_absent_or_null(self) -> None:
        """Given legacy/default settings; When serialized; Then retain the shipped engine shape."""
        expected = {
            "timezone": "UTC", "shutdown_grace_seconds": 30, "max_event_bytes": 262144,
            "max_batch_events": 100, "log_level": "INFO",
        }

        for raw in ({}, {"log_file": None}):
            with self.subTest(raw=raw):
                engine = EngineConfig.model_validate(raw)

                self.assertIsNone(engine.log_file)
                self.assertEqual(engine.model_dump(), expected)
                self.assertEqual(json.loads(engine.model_dump_json()), expected)

    def test_preserves_snapshot_when_file_and_level_change(self) -> None:
        """Given a historical routing config; When log sinks change; Then retain bytes and hash."""
        text = MINIMAL.replace("engine: {}", 'engine: {log_file: "./logs/relay.jsonl", '
                               'log_level: WARNING}')

        parsed = parse_configuration(text, builtin_registry(), ENVIRONMENT)

        self.assertEqual(parsed.config.engine.log_file, "./logs/relay.jsonl")
        self.assertEqual(parsed.config.engine.model_dump()["log_file"], "./logs/relay.jsonl")
        self.assertEqual(parsed.snapshot.rules_json, PHASE2_RULES_JSON)
        self.assertEqual(parsed.snapshot.config_hash, PHASE2_CONFIG_HASH)

    def test_rejects_path_when_blank_nul_or_wrong_type_is_configured(self) -> None:
        """Given invalid file paths; When parsing; Then reject safely at the config boundary."""
        invalid: tuple[JsonValue, ...] = ("", " \t\n", "private-path\x00canary", 42, True, [])
        for value in invalid:
            text = json.dumps({"schema_version": 1, "engine": {"log_file": value}})
            with self.subTest(value=value), self.assertRaises(ConfigurationError) as raised:
                parse_configuration(text, builtin_registry(), {})

            self.assertEqual(str(raised.exception),
                             "invalid configuration at config.engine.log_file: invalid value")


class LogFileCommandTests(TestCase):
    def invoke(self, directory: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "relay_engine", *arguments], cwd=directory,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True, text=True, check=False, timeout=15,
        )

    def test_leaves_no_artifacts_when_real_config_check_selects_unavailable_log(self) -> None:
        """Given a nonexistent log parent; When config check runs; Then validate without I/O."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "relay.yaml"
            config.write_text('schema_version: 1\nengine: {log_file: missing/log.jsonl}\n',
                              encoding="utf-8")

            result = self.invoke(root, "config", "check", "-c", config.name)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            self.assertEqual(sorted(path.name for path in root.iterdir()), [config.name])

    def test_keeps_log_cold_when_inspection_commands_read_database(self) -> None:
        """Given a valid DB and configured file; When cold commands run; Then create no log."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "relay.yaml"
            config.write_text('schema_version: 1\nengine: {log_file: cold.jsonl}\n'
                              'storage: {sqlite_path: relay.db}\n', encoding="utf-8")
            migrated = self.invoke(root, "db", "migrate", "-c", config.name)
            self.assertEqual(migrated.returncode, 0, migrated.stderr)
            commands = (("status",), ("health",), ("queue", "list"), ("dlq", "list"),
                        ("dlq", "show", "missing"))

            for command in commands:
                with self.subTest(command=command):
                    result = self.invoke(root, *command, "-c", config.name)

                    expected = 1 if command in (("health",), ("dlq", "show", "missing")) else 0
                    self.assertEqual(result.returncode, expected, result.stderr)
                    self.assertFalse((root / "cold.jsonl").exists())

    def test_fails_safely_when_run_cannot_open_log_file(self) -> None:
        """Given an unavailable log parent; When real run starts; Then fail before SQLite opens."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "relay.yaml"
            config.write_text('schema_version: 1\nengine: {log_file: private-canary/log.jsonl}\n'
                              'storage: {sqlite_path: relay.db}\n', encoding="utf-8")

            result = self.invoke(root, "run", "-c", config.name)

            leading, diagnostic = result.stderr.split("\n", 1)
            self.assertEqual((result.returncode, result.stdout, leading),
                             (1, "", "invalid runtime configuration"))
            self.assertEqual(json.loads(diagnostic), expected_diagnostic({
                'code': 'configuration_invalid', 'field': 'engine.log_file',
                'reason': 'cannot open log file',
            }, 'invalid configuration at engine.log_file: cannot open log file', 'log_file'))
            self.assertNotIn('private-canary', result.stderr)
            self.assertFalse((root / "relay.db").exists())
            self.assertFalse((root / "private-canary").exists())
