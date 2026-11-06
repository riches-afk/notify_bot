import json
import os
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL

ROOT = Path(__file__).resolve().parents[2]
MARKER = "private-acquisition-credential"


def source_text(options: str, websocket: bool = False) -> str:
    text = MINIMAL.replace(
        "url: https://api.example.org/events",
        "url: https://api.example.org/events\n" + options,
    )
    if websocket:
        text = text.replace("http_json_poll", "ws_json").replace("https://", "wss://")
    return text


def check_cli(text: str) -> subprocess.CompletedProcess[str]:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "credentials.yaml"
        path.write_text(text, encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-m", "relay_engine", "config", "check", "-c", str(path)],
            cwd=ROOT,
            env={**os.environ, **ENVIRONMENT, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True, text=True, check=False, timeout=10,
        )


def snapshot_rules(text: str) -> str:
    checked = parse_configuration(text, builtin_registry(), ENVIRONMENT)
    return checked.snapshot.rules_json


class NamesOnlyEnvironment(Mapping[str, str]):
    def __getitem__(self, key: str) -> str:
        raise AssertionError("config check must not read environment values")

    def __contains__[T](self, key: T) -> bool:
        return key in ENVIRONMENT

    def __iter__(self) -> Iterator[str]:
        return iter(ENVIRONMENT)

    def __len__(self) -> int:
        return len(ENVIRONMENT)


class CredentialBoundaryTests(TestCase):
    def test_rejects_literals_when_header_is_outside_public_allowlist(self) -> None:
        """Given non-public header literals; When checking; Then reject without echoing values."""
        for websocket in (False, True):
            for name in (
                "X-API-Token", "x_api_token", "X-Api-Key", "AUTHORIZATION", "X-Vendor-Login"
            ):
                text = source_text(f"      headers: {{{name}: {MARKER}}}", websocket)

                with self.subTest(name=name, websocket=websocket):
                    with self.assertRaises(ConfigurationError) as raised:
                        parse_configuration(text, builtin_registry(), ENVIRONMENT)

                    self.assertIn("sources.0.options.headers", raised.exception.path)
                    self.assertNotIn(MARKER, str(raised.exception))

    def test_rejects_literals_when_query_name_indicates_credentials(self) -> None:
        """Given credential-key variants; When checking; Then reject rather than drop parameters."""
        for name in (
            "api_key", "API-KEY", "ApiKey", "access_token", "Access-Token", "X_API_TOKEN",
            "password", "client_secret", "authorization", "signature",
        ):
            text = source_text(f"      query_params: {{{name}: {MARKER}}}")

            with self.subTest(name=name):
                with self.assertRaises(ConfigurationError) as raised:
                    parse_configuration(text, builtin_registry(), ENVIRONMENT)

                self.assertEqual(raised.exception.path, "sources.0.options.query_params")
                self.assertNotIn(MARKER, str(raised.exception))

    def test_preserves_metadata_when_public_headers_and_query_are_literal(self) -> None:
        """Given public metadata; When checking; Then keep acquisition values unchanged."""
        text = source_text(
            "      headers: {Accept: application/json, User-Agent: relay-engine, "
            "Content-Type: application/json}\n"
            "      query_params: {category: news, page: '2', locale: en-US}"
        )

        checked = parse_configuration(text, builtin_registry(), ENVIRONMENT)

        self.assertEqual(
            checked.config.sources[0].options["query_params"],
            {"category": "news", "page": "2", "locale": "en-US"},
        )
        self.assertEqual(
            checked.config.sources[0].options["headers"],
            {"Accept": "application/json", "User-Agent": "relay-engine",
             "Content-Type": "application/json"},
        )

    def test_checks_names_only_when_secret_headers_use_exact_references(self) -> None:
        """Given source ENV references; When checking; Then require names without value reads."""
        for websocket in (False, True):
            for name in ("X-API-Token", "x_api_key", "Authorization", "X-Vendor-Login"):
                text = source_text(
                    f"      headers: {{{name}: '${{ENV:MARKET_API_AUTH}}'}}", websocket
                )

                with self.subTest(name=name, websocket=websocket):
                    checked = parse_configuration(text, builtin_registry(), NamesOnlyEnvironment())

                    self.assertEqual(
                        checked.config.sources[0].options["headers"],
                        {name: "${ENV:MARKET_API_AUTH}"},
                    )

    def test_reports_name_when_source_environment_is_missing(self) -> None:
        """Given an unset source variable; When checking; Then report only its name and path."""
        text = source_text("      headers: {X-API-Token: '${ENV:MISSING_SOURCE_AUTH}'}")

        with self.assertRaises(ConfigurationError) as raised:
            parse_configuration(text, builtin_registry(), ENVIRONMENT)

        self.assertEqual(raised.exception.path, "sources.0.options.headers.X-API-Token")
        self.assertIn("MISSING_SOURCE_AUTH", str(raised.exception))
        for value in ENVIRONMENT.values():
            self.assertNotIn(value, str(raised.exception))

    def test_rejects_interpolation_when_reference_is_not_an_exact_secret_header(self) -> None:
        """Given partial or misplaced interpolation; When checking; Then reject all forms."""
        for options in (
            "headers: {X-API-Token: 'Bearer ${ENV:MARKET_API_AUTH}'}",
            "headers: {Authorization: '${ENV:MARKET_API_AUTH}suffix'}",
            "headers: {Accept: '${ENV:MARKET_API_AUTH}'}",
            "query_params: {category: '${ENV:MARKET_API_AUTH}'}",
            "query_params: {category: '${OTHER}'}",
        ):
            text = source_text("      " + options)

            with self.subTest(options=options), self.assertRaises(ConfigurationError):
                parse_configuration(text, builtin_registry(), ENVIRONMENT)

    def test_rejects_config_when_cli_receives_literal_credentials(self) -> None:
        """Given plaintext source credentials; When invoking the CLI; Then fail with safe output."""
        for options in (
            f"headers: {{X-API-Token: {MARKER}}}", f"query_params: {{api_key: {MARKER}}}"
        ):
            text = source_text("      " + options)

            result = check_cli(text)

            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertNotIn(MARKER, result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_accepts_config_when_cli_receives_public_metadata_and_source_reference(self) -> None:
        """Given public query and source ENV reference; When invoking the CLI; Then succeed."""
        text = source_text(
            "      headers: {Accept: application/json, X-API-Token: '${ENV:MARKET_API_AUTH}'}\n"
            "      query_params: {category: news}"
        )

        result = check_cli(text)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        for value in ENVIRONMENT.values():
            self.assertNotIn(value, result.stdout)

    def test_excludes_acquisition_when_building_routing_snapshot(self) -> None:
        """Given acquisition payloads; When projecting routing; Then retain source identity only."""
        for websocket in (False, True):
            options = f"      headers: {{User-Agent: {MARKER}}}\n"
            options += (
                f"      subscription_json: {{opaque: {MARKER}}}" if websocket
                else f"      query_params: {{category: {MARKER}}}"
            )
            text = source_text(options, websocket)

            rules = snapshot_rules(text)

            self.assertNotIn(MARKER, rules)
            self.assertEqual(json.loads(rules)["sources"], [{"id": "feed"}])

    def test_preserves_replay_when_projecting_routing_configuration(self) -> None:
        """Given ordered transforms and destinations; When projecting; Then retain replay inputs."""
        text = MINIMAL.replace(
            "    target_ids: [alerts]",
            "      - plugin: text_replace\n        options: {old: alert, new: notice}\n"
            "      - plugin: text_prefix\n        options: {prefix: bulletin}\n"
            "    target_ids: [alerts]",
        ) + "\n  - id: later\n    source_ids: [feed]\n    target_ids: [alerts]\n"

        payload = json.loads(snapshot_rules(text))

        self.assertEqual(payload["clients"], [{"id": "notices", "plugin": "apprise"}])
        self.assertEqual(payload["targets"], [{
            "id": "alerts", "client_id": "notices",
            "destination": {"url_env": "TELEGRAM_APPRISE_URL"},
        }])
        self.assertEqual([route["id"] for route in payload["routes"]], ["route", "later"])
        self.assertEqual(payload["routes"][0]["processors"], [
            {"plugin": "json_to_text",
             "options": {"template": "{title}", "missing_field": "reject"}},
            {"plugin": "text_replace", "options": {"old": "alert", "new": "notice"}},
            {"plugin": "text_prefix", "options": {"prefix": "bulletin"}},
        ])

    def test_changes_payload_when_processor_options_change(self) -> None:
        """Given different processor options; When projecting; Then preserve routing differences."""
        original = snapshot_rules(MINIMAL)
        text = MINIMAL.replace('"{title}"', '"Notice: {title}"')

        changed = snapshot_rules(text)

        self.assertNotEqual(original, changed)

    def test_keeps_payload_when_acquisition_configuration_changes(self) -> None:
        """Given changed acquisition options; When projecting; Then keep the same routing data."""
        original = snapshot_rules(MINIMAL)
        text = source_text("      query_params: {category: news}").replace(
            "https://api.example.org/events", "https://other.example.org/messages"
        )

        changed = snapshot_rules(text)

        self.assertEqual(original, changed)

    def test_keeps_hash_when_actual_source_environment_values_change(self) -> None:
        """Given source references; When rotating ENV values; Then routing hash stays stable."""
        text = source_text("      headers: {X-API-Token: '${ENV:MARKET_API_AUTH}'}")
        first = parse_configuration(text, builtin_registry(), ENVIRONMENT).snapshot
        changed = {name: "rotated-private-value" for name in ENVIRONMENT}

        second = parse_configuration(text, builtin_registry(), changed).snapshot

        self.assertEqual(first, second)
        self.assertNotIn("rotated-private-value", second.rules_json)
