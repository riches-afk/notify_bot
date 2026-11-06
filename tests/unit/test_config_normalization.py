import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pydantic import JsonValue

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import JsonFieldCondition
from relay_engine.infrastructure.plugin_schemas import (
    HttpOptions,
    JsonFieldOptions,
    WebSocketOptions,
)
from relay_engine.infrastructure.registry import builtin_registry
from tests.unit import test_cli
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class ConfigNormalizationTests(TestCase):
    def test_retains_effective_source_options_when_defaults_or_coercion_apply(self) -> None:
        """Given HTTP/WS options; When parsing; Then retain validated values and defaults."""
        websocket = MINIMAL.replace("plugin: http_json_poll", "plugin: ws_json").replace(
            "https://api.example.org/events", "wss://api.example.org/events"
        ).replace("content_path: payload", 'content_path: payload\n      heartbeat_seconds: "40"')
        cases = (
            (
                MINIMAL,
                HttpOptions(
                    url="https://api.example.org/events", external_id_path="id",
                    content_path="payload", content_kind="json",
                ),
            ),
            (
                websocket,
                WebSocketOptions(
                    url="wss://api.example.org/events", external_id_path="id",
                    content_path="payload", content_kind="json", heartbeat_seconds=40,
                ),
            ),
        )

        for text, expected in cases:
            with self.subTest(schema=type(expected).__name__):
                parsed = parse_configuration(text, builtin_registry(), ENVIRONMENT)

                self.assertEqual(parsed.config.sources[0].options, expected.model_dump(mode="json"))

    def test_retains_effective_client_options_when_numbers_are_quoted(self) -> None:
        """Given quoted client numbers; When parsing; Then return integers and omitted defaults."""
        text = MINIMAL.replace(
            "options: {}", 'options: {timeout_seconds: "30", max_concurrency: "3"}'
        )

        parsed = parse_configuration(text, builtin_registry(), ENVIRONMENT)

        self.assertEqual(parsed.config.clients[0].options, {
            "timeout_seconds": 30, "max_concurrency": 3, "internal_retries": 0,
        })

    def test_retains_effective_processor_options_when_boolean_is_quoted(self) -> None:
        """Given quoted processor boolean; When parsing; Then normalize it and add defaults."""
        text = MINIMAL.replace("content_kind: json", "content_kind: text").replace(
            'plugin: json_to_text\n        options: {template: "{title}", missing_field: reject}',
            'plugin: keyword_filter\n'
            '        options: {keywords: [Notice], case_sensitive: "false"}',
        )

        parsed = parse_configuration(text, builtin_registry(), ENVIRONMENT)

        self.assertEqual(parsed.config.routes[0].processors[0].options, {
            "keywords": ["Notice"], "case_sensitive": False, "exclude": False,
        })

    def test_rejects_lease_when_quoted_timeout_reaches_or_exceeds_margin(self) -> None:
        """Given a 120s lease; When quoted timeouts reach its margin; Then reject the lease."""
        for timeout in ("200", "115"):
            text = MINIMAL.replace("options: {}", f'options: {{timeout_seconds: "{timeout}"}}')

            with self.subTest(timeout=timeout):
                with self.assertRaises(ConfigurationError) as raised:
                    parse_configuration(text, builtin_registry(), ENVIRONMENT)

                self.assertEqual(raised.exception.path, "workers.delivery_lease_seconds")

    def test_accepts_lease_when_quoted_timeout_is_below_margin(self) -> None:
        """Given a 120s lease and 114s timeout; When parsing; Then retain the usable timeout."""
        text = MINIMAL.replace("options: {}", 'options: {timeout_seconds: "114"}')

        parsed = parse_configuration(text, builtin_registry(), ENVIRONMENT)

        self.assertEqual(parsed.config.clients[0].options["timeout_seconds"], 114)

    def test_hashes_equally_when_equivalent_plugin_defaults_are_explicit(self) -> None:
        """Given omitted/explicit defaults; When parsing; Then hash the same effective options."""
        baseline = parse_configuration(MINIMAL, builtin_registry(), ENVIRONMENT).snapshot
        cases = (
            MINIMAL.replace("content_path: payload", "content_path: payload\n      method: GET"),
            MINIMAL.replace(
                "content_path: payload", "content_path: payload\n      items_path: null"
            ),
            MINIMAL.replace("options: {}", "options: {timeout_seconds: 15, internal_retries: 0, "
                            "max_concurrency: 2}"),
            MINIMAL.replace(", missing_field: reject", ""),
            MINIMAL.replace("options: {}", 'options: {timeout_seconds: "15"}'),
        )

        for index, text in enumerate(cases):
            with self.subTest(case=index):
                snapshot = parse_configuration(text, builtin_registry(), ENVIRONMENT).snapshot

                self.assertEqual(snapshot, baseline)

    def test_round_trips_operands_when_json_field_processors_are_normalized(self) -> None:
        """Given presence-sensitive operands; When parsing; Then schemas can read them again."""
        operands: tuple[dict[str, JsonValue], ...] = (
            {"path": "status", "operator": "exists"},
            {"path": "status", "operator": "in", "values": [None, "ready"]},
            {"path": "status", "operator": "equals", "value": None},
        )
        for options in operands:
            expected_options = JsonFieldOptions.model_validate(options)
            expected_condition = JsonFieldCondition.model_validate(options)
            text = MINIMAL.replace(
                'plugin: json_to_text\n'
                '        options: {template: "{title}", missing_field: reject}',
                f"plugin: json_field_filter\n        options: {json.dumps(options)}",
            ).replace(
                "when: {content_kind: json}", f"when: {{json_field: {json.dumps(options)}}}"
            )

            with self.subTest(operator=options["operator"]):
                parsed = parse_configuration(text, builtin_registry(), ENVIRONMENT)

                processor = parsed.config.routes[0].processors[0]
                self.assertEqual(
                    JsonFieldOptions.model_validate(processor.options), expected_options
                )
                condition = parsed.config.routes[0].when.json_field
                self.assertEqual(JsonFieldCondition.model_validate(condition), expected_condition)

    def test_rejects_cli_config_when_quoted_timeout_exceeds_lease(self) -> None:
        """Given a quoted excessive timeout; When checking the CLI; Then fail with a safe path."""
        text = MINIMAL.replace("options: {}", 'options: {timeout_seconds: "200"}')
        with TemporaryDirectory() as directory, patch.dict(os.environ, ENVIRONMENT):
            path = Path(directory) / "relay.yaml"
            path.write_text(text, encoding="utf-8")

            result = test_cli.CliTests().invoke(("config", "check", "-c", str(path)))

        self.assertEqual(result.returncode, 1)
        self.assertIn("workers.delivery_lease_seconds", result.stderr)
        self.assertEqual(result.stdout, "")
        for secret in ENVIRONMENT.values():
            self.assertNotIn(secret, result.stderr)
