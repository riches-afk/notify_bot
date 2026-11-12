import json
import os
import subprocess
import sys
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final
from unittest import TestCase
from unittest.mock import patch

from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.dlq_config import read_dlq_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.routing_snapshot import routing_snapshot_payload
from relay_engine.infrastructure.routing_snapshot_reader import decode_routing_snapshot
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.matrix_config_fixture import (
    EXAMPLE_CONFIG_HASH,
    EXAMPLE_RULES_JSON,
    MATRIX_ENVIRONMENT,
    MATRIX_OVERRIDES,
    MATRIX_REFERENCES,
    OVERRIDDEN_REFERENCES,
    NamesOnlyEnvironment,
    matrix_text,
)
from tests.unit.phase2_snapshot_fixture import PHASE2_CONFIG_HASH, PHASE2_RULES_JSON

ROOT: Final = Path(__file__).resolve().parents[2]


class MatrixSnapshotCompatibilityTests(TestCase):
    def test_preserves_historical_bytes_when_matrix_schema_is_registered(self) -> None:
        """Given shipped snapshots; When parsing new builtins; Then retain exact bytes/hashes."""
        example = (ROOT / "configs/relay.example.yaml").read_text(encoding="utf-8")
        for text, rules, config_hash in (
            (MINIMAL, PHASE2_RULES_JSON, PHASE2_CONFIG_HASH),
            (example, EXAMPLE_RULES_JSON, EXAMPLE_CONFIG_HASH),
        ):
            with self.subTest(config_hash=config_hash):
                parsed = parse_configuration(text, builtin_registry(), ENVIRONMENT)

                self.assertEqual(parsed.snapshot.rules_json.encode("utf-8"), rules.encode("utf-8"))
                self.assertEqual(parsed.snapshot.config_hash, config_hash)
                self.assertEqual(parsed.config.clients[0].options, {
                    "timeout_seconds": 15, "internal_retries": 0, "max_concurrency": 2,
                })

    def test_round_trips_matrix_when_snapshot_keeps_only_client_and_room_references(self) -> None:
        """Given a Matrix client; When snapshotting/replaying; Then keep the existing wire shape."""
        expected = PHASE2_RULES_JSON.replace('"plugin":"apprise"', '"plugin":"matrix_e2ee"')
        expected = expected.replace("TELEGRAM_APPRISE_URL", "MATRIX_ROOM_ID")
        parsed = parse_configuration(matrix_text(), builtin_registry(), NamesOnlyEnvironment())

        replayed = decode_routing_snapshot(parsed.snapshot)

        self.assertEqual(parsed.snapshot.rules_json, expected)
        self.assertEqual(parsed.snapshot.config_hash, sha256(expected.encode("utf-8")).hexdigest())
        self.assertEqual(replayed, routing_snapshot_payload(parsed.config))
        self.assertEqual(replayed.targets[0].destination, {"url_env": "MATRIX_ROOM_ID"})
        serialized = json.dumps(replayed.model_dump(mode="json"), sort_keys=True,
                                separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        self.assertEqual(serialized, expected)

    def test_preserves_old_replay_when_captured_snapshot_is_decoded(self) -> None:
        """Given a pre-Matrix snapshot; When decoding; Then preserve its exact canonical payload."""
        historical = RoutingSnapshot(PHASE2_CONFIG_HASH, PHASE2_RULES_JSON)

        replayed = decode_routing_snapshot(historical)

        self.assertEqual(replayed.clients[0].plugin, "apprise")
        self.assertEqual(replayed.targets[0].destination, {"url_env": "TELEGRAM_APPRISE_URL"})
        self.assertEqual(json.dumps(replayed.model_dump(mode="json"), sort_keys=True,
                                    separators=(",", ":")), PHASE2_RULES_JSON)

    def test_keeps_snapshot_when_matrix_options_names_paths_or_values_change(self) -> None:
        """Given changed Matrix execution inputs; When projecting routing; Then exclude them all."""
        original = parse_configuration(matrix_text(), builtin_registry(), NamesOnlyEnvironment())
        environment = {
            **{name: "rotated-private-value" for _, name in OVERRIDDEN_REFERENCES},
            "MATRIX_ROOM_ID": "!another-room:example.org",
        }

        changed = parse_configuration(
            matrix_text(MATRIX_OVERRIDES), builtin_registry(), environment,
        )

        self.assertEqual(changed.snapshot, original.snapshot)
        self.assertNotEqual(changed.config.clients[0].options, original.config.clients[0].options)
        for value in (*environment.values(), "./private/crypto"):
            self.assertNotIn(value, changed.snapshot.rules_json)

    def test_loads_base_only_when_matrix_secrets_and_plugins_are_unavailable(self) -> None:
        """Given cold DLQ configuration; When loading; Then skip Matrix schemas/secrets/leases."""
        text = matrix_text({"access_token": "private-literal"}).replace(
            "workers: {}", "workers: {delivery_lease_seconds: 1}",
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "relay.yaml"
            path.write_text(text, encoding="utf-8")
            with (
                patch("os.environ", {}),
                patch("relay_engine.infrastructure.registry.Registry.discover",
                      side_effect=AssertionError("cold plugin discovery")),
                patch("relay_engine.infrastructure.secrets.SecretResolver.require",
                      side_effect=AssertionError("cold secret preflight")),
                patch("relay_engine.infrastructure.secrets.SecretResolver.get",
                      side_effect=AssertionError("cold secret read")),
            ):
                config = read_dlq_configuration(path)

        self.assertEqual(config.clients[0].options, {"access_token": "private-literal"})
        self.assertEqual(config.targets[0].destination, {"url_env": "MATRIX_ROOM_ID"})


class MatrixConfigCheckCliTests(TestCase):
    def invoke_check(
        self, text: str, environment: Mapping[str, str] = MATRIX_ENVIRONMENT,
    ) -> subprocess.CompletedProcess[str]:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "relay.yaml"
            path.write_text(text, encoding="utf-8")
            parent_environment = {
                name: value for name, value in os.environ.items() if not name.startswith("MATRIX_")
            }
            result = subprocess.run(
                [sys.executable, "-B", "-m", "relay_engine", "config", "check", "-c", str(path)],
                cwd=directory,
                env={**parent_environment, **environment, "PYTHONPATH": os.pathsep.join((
                    str(ROOT / "tests/unit/matrix_config_guard"), str(ROOT / "src"),
                ))},
                capture_output=True, text=True, check=False, timeout=10,
            )
            self.assertEqual(sorted(entry.name for entry in Path(directory).iterdir()), [path.name])
            return result

    def test_checks_cli_when_only_placeholder_matrix_values_are_present(self) -> None:
        """Given unusable placeholders and blocked SDK/I/O; When checking CLI; Then exit zero."""
        result = self.invoke_check(matrix_text())

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("configuration valid: sha256=", result.stdout)
        self.assertEqual(result.stderr, "")
        for value in MATRIX_ENVIRONMENT.values():
            self.assertNotIn(value, result.stdout)

    def test_reports_cli_field_when_each_matrix_name_or_room_name_is_missing(self) -> None:
        """Given one missing name; When checking the real CLI; Then fail safely at that field."""
        for field, name in (*MATRIX_REFERENCES, ("room", "MATRIX_ROOM_ID")):
            environment = {key: value for key, value in MATRIX_ENVIRONMENT.items() if key != name}

            with self.subTest(name=name):
                result = self.invoke_check(matrix_text(), environment)

                self.assertEqual(result.returncode, 1, result.stderr)
                path = ("targets.0.destination.url_env" if field == "room"
                        else f"clients.0.options.{field}")
                self.assertIn(path, result.stderr)
                self.assertIn(name, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertNotIn("Traceback", result.stderr)
                for value in MATRIX_ENVIRONMENT.values():
                    self.assertNotIn(value, result.stderr)

    def test_rejects_cli_when_matrix_lease_equals_timeout_plus_margin(self) -> None:
        """Given a 35-second lease/default timeout; When checking CLI; Then reject equality."""
        text = matrix_text().replace("workers: {}", "workers: {delivery_lease_seconds: 35}")

        result = self.invoke_check(text)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("workers.delivery_lease_seconds", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)
