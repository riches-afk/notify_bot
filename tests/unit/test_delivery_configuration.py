from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from relay_engine.domain import client_options
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure import plugin_schemas
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import WorkerConfig
from relay_engine.infrastructure.registry import builtin_registry
from tests.unit import test_cli
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.phase2_snapshot_fixture import PHASE2_CONFIG_HASH, PHASE2_RULES_JSON

WORKER_LIMITS = """workers:
  delivery_client_rate_limits: {notices: 2.5}
  delivery_target_limits:
    alerts: {max_concurrency: 3, rate_per_second: 0.5}"""


class DeliveryConfigurationTests(TestCase):
    def test_preserves_alias_when_existing_consumers_import_apprise_options(self) -> None:
        """Given old and domain imports; When resolving schemas; Then retain one model type."""
        schema = plugin_schemas.AppriseOptions

        self.assertIs(schema, client_options.AppriseOptions)

    def test_normalizes_options_when_client_numbers_are_quoted(self) -> None:
        """Given nonstrict options; When validating; Then preserve defaults and coercion."""
        options = client_options.AppriseOptions.model_validate({"timeout_seconds": "7"})

        self.assertEqual(options.model_dump(mode="json"), {
            "timeout_seconds": 7, "internal_retries": 0, "max_concurrency": 2,
        })

    def test_rejects_options_when_constraints_or_unknown_fields_are_supplied(self) -> None:
        """Given invalid client options; When validating; Then keep the shipped strict shape."""
        for options in (
            {"timeout_seconds": 0}, {"max_concurrency": 0}, {"internal_retries": 1},
            {"unknown": "private-marker"},
        ):
            with self.subTest(options=options), self.assertRaises(ValidationError):
                client_options.AppriseOptions.model_validate(options)

    def test_retains_worker_limits_when_current_ids_are_configured(self) -> None:
        """Given known IDs and finite rates; When parsing; Then retain operational controls."""
        text = MINIMAL.replace("workers: {}", WORKER_LIMITS)

        workers = parse_configuration(text, builtin_registry(), ENVIRONMENT).config.workers

        self.assertEqual(workers.delivery_client_rate_limits, {"notices": 2.5})
        self.assertEqual(workers.delivery_target_limits["alerts"].max_concurrency, 3)
        self.assertEqual(workers.delivery_target_limits["alerts"].rate_per_second, 0.5)

    def test_uses_serial_target_when_only_target_id_is_configured(self) -> None:
        """Given an empty target override; When parsing; Then default to serial/unlimited."""
        text = MINIMAL.replace("workers: {}", "workers: {delivery_target_limits: {alerts: {}}}")

        target = parse_configuration(text, builtin_registry(), ENVIRONMENT).config.workers

        self.assertEqual(target.delivery_target_limits["alerts"].max_concurrency, 1)
        self.assertIsNone(target.delivery_target_limits["alerts"].rate_per_second)

    def test_rejects_limit_references_when_ids_are_unknown(self) -> None:
        """Given unknown IDs; When parsing; Then report the operational map path safely."""
        for field, value in (
            ("delivery_client_rate_limits", "1"), ("delivery_target_limits", "{}"),
        ):
            text = MINIMAL.replace("workers: {}", f"workers: {{{field}: {{missing: {value}}}}}")

            with self.subTest(field=field), self.assertRaises(ConfigurationError) as raised:
                parse_configuration(text, builtin_registry(), ENVIRONMENT)

            self.assertEqual(raised.exception.path, f"workers.{field}.missing")

    def test_rejects_limits_when_rates_or_capacity_are_invalid(self) -> None:
        """Given nonfinite/nonpositive rates or capacity; When parsing; Then reject the controls."""
        cases = (
            "delivery_client_rate_limits: {notices: 0}",
            "delivery_client_rate_limits: {notices: -1}",
            'delivery_client_rate_limits: {notices: "nan"}',
            'delivery_client_rate_limits: {notices: "inf"}',
            "delivery_target_limits: {alerts: {max_concurrency: 0}}",
            "delivery_target_limits: {alerts: {rate_per_second: 0}}",
            'delivery_target_limits: {alerts: {rate_per_second: "nan"}}',
            'delivery_target_limits: {alerts: {rate_per_second: "inf"}}',
            "delivery_target_limits: {alerts: {unknown: private-marker}}",
        )
        for fields in cases:
            text = MINIMAL.replace("workers: {}", f"workers: {{{fields}}}")

            with self.subTest(fields=fields), self.assertRaises(ConfigurationError) as raised:
                parse_configuration(text, builtin_registry(), ENVIRONMENT)

            self.assertIn("workers.delivery_", raised.exception.path)
            self.assertNotIn("private-marker", str(raised.exception))

    def test_preserves_phase2_bytes_when_operational_controls_change(self) -> None:
        """Given captured routing bytes; When changing worker limits; Then preserve the snapshot."""
        text = MINIMAL.replace("workers: {}", WORKER_LIMITS)

        snapshot = parse_configuration(text, builtin_registry(), ENVIRONMENT).snapshot

        self.assertEqual(snapshot.config_hash, PHASE2_CONFIG_HASH)
        self.assertEqual(snapshot.rules_json, PHASE2_RULES_JSON)

    def test_preserves_example_hash_when_operational_controls_change(self) -> None:
        """Given the full example; When adding worker controls; Then preserve its canonical hash."""
        example = Path(__file__).resolve().parents[2] / "configs/relay.example.yaml"
        text = example.read_text(encoding="utf-8").replace(
            "workers:", "workers:\n  delivery_client_rate_limits: {}\n  delivery_target_limits: {}",
        )

        snapshot = parse_configuration(text, builtin_registry(), ENVIRONMENT).snapshot

        self.assertEqual(snapshot.config_hash,
                         "bb3be19a881f7f5429db952981c2297efac7e47ba50a81fa655d4aa2a562ba94")

    def test_uses_independent_empty_maps_when_worker_defaults_are_created(self) -> None:
        """Given separate worker configs; When mutating one map; Then preserve the other default."""
        first, second = WorkerConfig(), WorkerConfig()

        first.delivery_client_rate_limits["notices"] = 1.0

        self.assertEqual(second.delivery_client_rate_limits, {})

    def test_validates_cli_when_operational_controls_are_known(self) -> None:
        """Given a local config with known controls; When checking the CLI; Then accept it."""
        with TemporaryDirectory() as directory, patch.dict("os.environ", ENVIRONMENT):
            path = Path(directory) / "relay.yaml"
            path.write_text(MINIMAL.replace("workers: {}", WORKER_LIMITS), encoding="utf-8")

            result = test_cli.CliTests().invoke(("config", "check", "-c", str(path)))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("valid", result.stdout)

    def test_rejects_cli_when_operational_target_is_unknown(self) -> None:
        """Given an unknown local target control; When checking the CLI; Then fail safely."""
        text = MINIMAL.replace("workers: {}", "workers: {delivery_target_limits: {missing: {}}}")
        with TemporaryDirectory() as directory, patch.dict("os.environ", ENVIRONMENT):
            path = Path(directory) / "relay.yaml"
            path.write_text(text, encoding="utf-8")

            result = test_cli.CliTests().invoke(("config", "check", "-c", str(path)))

        self.assertEqual(result.returncode, 1)
        self.assertIn("workers.delivery_target_limits.missing", result.stderr)
        self.assertEqual(result.stdout, "")
