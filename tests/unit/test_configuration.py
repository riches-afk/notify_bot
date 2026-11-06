import hashlib
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import yaml

from relay_engine.application.config_check import check_configuration
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import (
    builtin_registry,
)
from tests.unit.config_capabilities import (
    add_text_target,
    registry_with_text_only_client,
    registry_with_text_only_http_source,
)
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class ConfigurationTests(TestCase):
    def parse(self, text: str = MINIMAL) -> str:
        return parse_configuration(text, builtin_registry(), ENVIRONMENT).snapshot.rules_json

    def test_checks_document_when_complete_example_is_supplied(self) -> None:
        """Given the design example; When checking it; Then validate without a DB or factory."""
        path = Path(__file__).resolve().parents[2] / "configs/relay.example.yaml"

        with patch.dict("os.environ", ENVIRONMENT):
            checked = check_configuration(path)

        self.assertEqual(len(checked.config.sources), 2)
        self.assertEqual(len(checked.config.routes), 2)

    def test_rejects_config_when_structure_or_references_are_invalid(self) -> None:
        """Given malformed configuration; When checking; Then report a safe field path."""
        cases = (
            (MINIMAL + "unknown: private-marker\n", "unknown"),
            (
                MINIMAL.replace("id: alerts", "id: feed", 1).replace("[alerts]", "[missing]"),
                "routes.0.target_ids",
            ),
            (MINIMAL.replace("client_id: notices", "client_id: missing"), "targets.0.client_id"),
            (MINIMAL.replace("[feed]", "[missing]"), "routes.0.source_ids"),
            (MINIMAL.replace("[alerts]", "[alerts, alerts]"), "routes.0.target_ids"),
            (MINIMAL.replace("https://", "file://"), "sources.0.options.url"),
            (MINIMAL.replace("https://", "http://"), "sources.0.options.url"),
            (MINIMAL.replace("content_kind: json", "content_kind: image"), "content_kind"),
            (MINIMAL.replace("options: {}", "options: {timeout_seconds: 0}"), "timeout_seconds"),
            (MINIMAL.replace("workers: {}", "workers: {delivery_lease_seconds: 20}"), "workers"),
            (MINIMAL.replace("plugin: apprise", "plugin: untrusted:path"), "clients.0.plugin"),
            (
                MINIMAL.replace("options: {}", "options: {unknown: private-marker}"),
                "options.unknown",
            ),
            (MINIMAL.replace('"{title}"', '"{title.__class__}"'), "template"),
            (MINIMAL.replace('"{title}"', '"${ENV:STREAM_AUTH}"'), "template"),
        )

        for text, path in cases:
            with self.subTest(path=path), self.assertRaises(ConfigurationError) as raised:
                self.parse(text)
            self.assertIn(path, str(raised.exception))
            self.assertNotIn("private-marker", str(raised.exception))

    def test_rejects_route_when_source_kind_cannot_match_filter(self) -> None:
        """Given a text source and JSON filter; When validating; Then report the filter path."""
        text = MINIMAL.replace("content_kind: json", "content_kind: text", 1)

        with self.assertRaises(ConfigurationError) as raised:
            self.parse(text)

        self.assertEqual(raised.exception.path, "routes.0.when.content_kind")

    def test_rejects_route_when_ordered_processor_input_is_unsupported(self) -> None:
        """Given reversed transforms; When validating; Then reject processor zero."""
        first = (
            "      - plugin: json_to_text\n"
            '        options: {template: "{title}", missing_field: reject}'
        )
        second = (
            "      - plugin: text_prefix\n"
            "        options: {prefix: alert}\n"
            "      - plugin: json_to_text\n"
            '        options: {template: "{title}", missing_field: reject}'
        )
        text = MINIMAL.replace(
            first,
            second,
        )

        with self.assertRaises(ConfigurationError) as raised:
            self.parse(text)

        self.assertEqual(raised.exception.path, "routes.0.processors.0")

    def test_accepts_route_when_processors_propagate_kind_in_order(self) -> None:
        """Given JSON-to-text then text-prefix; When validating; Then accept text delivery."""
        text = add_text_target(MINIMAL).replace(
            "        options: {template: \"{title}\", missing_field: reject}",
            "        options: {template: \"{title}\", missing_field: reject}\n"
            "      - plugin: text_prefix\n        options: {prefix: alert}",
        )

        parse_configuration(text, registry_with_text_only_client(), ENVIRONMENT)

    def test_accepts_text_source_when_text_processor_and_targets_match(self) -> None:
        """Given a configured text source; When validating; Then retain text through the route."""
        text = MINIMAL.replace("content_kind: json", "content_kind: text").replace(
            "when: {content_kind: json}", "when: {content_kind: text}"
        ).replace(
            "plugin: json_to_text\n        options: {template: \"{title}\", missing_field: reject}",
            "plugin: text_prefix\n        options: {prefix: alert}",
        )

        self.parse(text)

    def test_accepts_json_source_when_apprise_accepts_json(self) -> None:
        """Given configured JSON and Apprise; When validating; Then retain JSON delivery."""
        text = MINIMAL.replace(
            "    processors:\n      - plugin: json_to_text\n"
            '        options: {template: "{title}", missing_field: reject}',
            "    processors: []",
        )

        self.parse(text)

    def test_rejects_source_when_configured_kind_exceeds_plugin_capabilities(self) -> None:
        """Given JSON source options and text-only metadata; When validating; Then report source."""
        text = MINIMAL.replace("plugin: http_json_poll", "plugin: text_http", 1)

        with self.assertRaises(ConfigurationError) as raised:
            parse_configuration(
                text, registry_with_text_only_http_source(), ENVIRONMENT
            )

        self.assertEqual(raised.exception.path, "sources.0.options.content_kind")

    def test_rejects_route_when_target_rejects_final_content_kind(self) -> None:
        """Given a JSON result and text-only target; When validating; Then report that target."""
        text = add_text_target(MINIMAL).replace(
            "    processors:\n      - plugin: json_to_text\n"
            '        options: {template: "{title}", missing_field: reject}',
            "    processors: []",
        )

        with self.assertRaises(ConfigurationError) as raised:
            parse_configuration(text, registry_with_text_only_client(), ENVIRONMENT)

        self.assertEqual(raised.exception.path, "routes.0.target_ids.1")

    def test_rejects_route_when_json_field_filter_has_text_source(self) -> None:
        """Given a text source and JSON field condition; When validating; Then reject condition."""
        text = MINIMAL.replace("content_kind: json", "content_kind: text", 1).replace(
            "when: {content_kind: json}",
            "when: {json_field: {path: title, operator: exists}}",
        )

        with self.assertRaises(ConfigurationError) as raised:
            self.parse(text)

        self.assertEqual(raised.exception.path, "routes.0.when.json_field")

    def test_skips_route_reachability_when_route_is_disabled(self) -> None:
        """Given disabled route; When validating; Then skip reachability only."""
        text = MINIMAL.replace("  - id: route\n", "  - id: route\n    enabled: false\n").replace(
            "content_kind: json", "content_kind: text", 1
        )

        self.parse(text)

    def test_rejects_yaml_when_keys_or_tags_are_unsafe(self) -> None:
        """Given unsafe YAML; When loading; Then reject duplicate/non-string keys and tags."""
        for text in (
            MINIMAL + "engine: {}",
            MINIMAL + "custom_value: .nan\n",
            "1: x\n1: y",
            "? [a, b]\n: value",
            "!!python/object/apply:os.system ['private-marker']",
            "!custom private-marker",
            "[",
        ):
            with self.subTest(text=text), self.assertRaises(ConfigurationError) as raised:
                self.parse(text)
            self.assertNotIn("private-marker", str(raised.exception))

    def test_rejects_config_when_environment_name_is_unset(self) -> None:
        """Given no destination environment; When checking; Then expose the name only."""
        with self.assertRaises(ConfigurationError) as raised:
            parse_configuration(MINIMAL, builtin_registry(), {})

        self.assertIn("targets.0.destination.url_env", str(raised.exception))
        self.assertIn("TELEGRAM_APPRISE_URL", str(raised.exception))

    def test_rejects_source_when_secret_header_environment_is_unset(self) -> None:
        """Given a missing source credential; When checking; Then report its name only."""
        environment = {"TELEGRAM_APPRISE_URL": "destination"}
        text = MINIMAL.replace(
            "url: https://api.example.org/events",
            "url: https://api.example.org/events\n"
            "      headers:\n"
            '        Authorization: "${ENV:MARKET_API_AUTH}"',
        )

        with self.assertRaises(ConfigurationError) as raised:
            parse_configuration(text, builtin_registry(), environment)

        self.assertIn("MARKET_API_AUTH", str(raised.exception))
        self.assertNotIn("destination", str(raised.exception))

    def test_rejects_secret_reference_when_used_outside_secret_field(self) -> None:
        """Given an ENV marker in a normal field; When parsing; Then reject interpolation."""
        text = MINIMAL.replace("https://api.example.org/events", "https://example.org/${ENV:X}")

        with self.assertRaises(ConfigurationError):
            self.parse(text)

    def test_hash_is_canonical_when_yaml_keys_or_secret_values_change(self) -> None:
        """Given equivalent rules; When normalizing; Then hash only normalized secret-free JSON."""
        first = parse_configuration(MINIMAL, builtin_registry(), ENVIRONMENT).snapshot
        changed_env = {name: "different-secret" for name in ENVIRONMENT}

        second = parse_configuration(MINIMAL, builtin_registry(), changed_env).snapshot

        self.assertEqual(first, second)
        self.assertEqual(first.config_hash, hashlib.sha256(first.rules_json.encode()).hexdigest())
        self.assertEqual(json.loads(first.rules_json)["routes"][0]["id"], "route")
        for value in ENVIRONMENT.values():
            self.assertNotIn(value, first.rules_json)

    def test_preserves_semantic_order_when_routes_or_processors_change(self) -> None:
        """Given ordered rules; When reversing routes/processors; Then produce another hash."""
        extra = (
            MINIMAL
            + """
  - id: second
    source_ids: [feed]
    when: {content_kind: json}
    processors: []
    target_ids: [alerts]
"""
        )
        reordered = extra[extra.index("  - id: second") :]
        prefix, first_route = extra.split("  - id: route", 1)

        original = self.parse(extra)
        changed = self.parse(prefix + reordered + "  - id: route" + first_route.split(reordered)[0])

        self.assertNotEqual(original, changed)

    def test_keeps_global_yaml_loader_when_private_loader_is_used(self) -> None:
        """Given PyYAML global behavior; When checking; Then leave SafeLoader untouched."""
        before = yaml.SafeLoader.yaml_constructors.copy()

        self.parse()

        self.assertEqual(yaml.SafeLoader.yaml_constructors, before)
