from unittest import TestCase

from pydantic import JsonValue

from relay_engine.contracts.plugins import ClientPluginCapabilities
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure import plugin_schemas
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.matrix_config_fixture import (
    MATRIX_DEFAULTS,
    MATRIX_ENVIRONMENT,
    MATRIX_OVERRIDES,
    MATRIX_REFERENCES,
    OVERRIDDEN_REFERENCES,
    NamesOnlyEnvironment,
    matrix_text,
)
from tests.unit.test_registry import PluginDescriptor


class MatrixConfigurationTests(TestCase):
    def test_normalizes_defaults_when_only_environment_names_are_available(self) -> None:
        """Given unreadable placeholder values; When parsing Matrix; Then retain schema defaults."""
        parsed = parse_configuration(matrix_text(), builtin_registry(), NamesOnlyEnvironment())

        self.assertEqual(parsed.config.clients[0].options, MATRIX_DEFAULTS)
        self.assertEqual(parsed.config.targets[0].destination, {"url_env": "MATRIX_ROOM_ID"})

    def test_retains_overrides_when_matrix_environment_names_are_changed(self) -> None:
        """Given nondefault names and controls; When parsing; Then use overrides without reads."""
        environment = NamesOnlyEnvironment(frozenset(
            [name for _, name in OVERRIDDEN_REFERENCES] + ["MATRIX_ROOM_ID"],
        ))

        parsed = parse_configuration(matrix_text(MATRIX_OVERRIDES), builtin_registry(), environment)

        self.assertEqual(parsed.config.clients[0].options, MATRIX_OVERRIDES)

    def test_reports_safe_field_when_each_matrix_environment_name_is_missing(self) -> None:
        """Given one missing credential name; When parsing; Then identify only its fixed path."""
        for field, name in MATRIX_REFERENCES:
            environment = NamesOnlyEnvironment(frozenset(MATRIX_ENVIRONMENT) - {name})

            with self.subTest(field=field):
                with self.assertRaises(ConfigurationError) as raised:
                    parse_configuration(matrix_text(), builtin_registry(), environment)

                self.assertEqual(raised.exception.path, f"clients.0.options.{field}")
                self.assertIn(name, str(raised.exception))
                for value in MATRIX_ENVIRONMENT.values():
                    self.assertNotIn(value, str(raised.exception))

    def test_reports_override_name_when_overridden_environment_is_missing(self) -> None:
        """Given overridden names but default environment; When parsing; Then require overrides."""
        with self.assertRaises(ConfigurationError) as raised:
            parse_configuration(matrix_text(MATRIX_OVERRIDES), builtin_registry(),
                                NamesOnlyEnvironment())

        self.assertEqual(raised.exception.path, "clients.0.options.homeserver_env")
        self.assertIn("OVERRIDE_MATRIX_HOMESERVER", str(raised.exception))

    def test_requires_target_name_when_matrix_room_environment_is_missing(self) -> None:
        """Given all client names but no room name; When parsing; Then preserve target preflight."""
        environment = NamesOnlyEnvironment(frozenset(name for _, name in MATRIX_REFERENCES))

        with self.assertRaises(ConfigurationError) as raised:
            parse_configuration(matrix_text(), builtin_registry(), environment)

        self.assertEqual(raised.exception.path, "targets.0.destination.url_env")
        self.assertIn("MATRIX_ROOM_ID", str(raised.exception))

    def test_rejects_lease_when_matrix_timeout_reaches_margin(self) -> None:
        """Given default/explicit timeouts; When lease equals or misses margin; Then reject it."""
        for timeout, lease in ((30, 35), (30, 34), (115, 120), (116, 120)):
            options: dict[str, JsonValue] = {} if timeout == 30 else {"timeout_seconds": timeout}
            text = matrix_text(options).replace(
                "workers: {}", f"workers: {{delivery_lease_seconds: {lease}}}",
            )

            with self.subTest(timeout=timeout, lease=lease):
                with self.assertRaises(ConfigurationError) as raised:
                    parse_configuration(text, builtin_registry(), NamesOnlyEnvironment())

                self.assertEqual(raised.exception.path, "workers.delivery_lease_seconds")

    def test_accepts_lease_when_matrix_timeout_is_strictly_below_margin(self) -> None:
        """Given default/explicit timeouts; When one second of extra lease remains; Then accept."""
        for timeout, lease in ((30, 36), (114, 120)):
            text = matrix_text({"timeout_seconds": timeout}).replace(
                "workers: {}", f"workers: {{delivery_lease_seconds: {lease}}}",
            )

            with self.subTest(timeout=timeout, lease=lease):
                parsed = parse_configuration(text, builtin_registry(), NamesOnlyEnvironment())

                self.assertEqual(parsed.config.clients[0].options["timeout_seconds"], timeout)

    def test_checks_longest_timeout_when_apprise_and_matrix_share_workers(self) -> None:
        """Given mixed Clients in either order; When either reaches the lease; Then reject it."""
        for matrix_timeout, apprise_timeout in ((40, 114), (114, 40)):
            for reverse in (False, True):
                matrix = ("  - {id: notices, plugin: matrix_e2ee, options: "
                          f"{{timeout_seconds: {matrix_timeout}}}}}\n")
                apprise = ("  - {id: legacy, plugin: apprise, options: "
                           f"{{timeout_seconds: {apprise_timeout}}}}}\n")
                clients = apprise + matrix if reverse else matrix + apprise
                text = matrix_text().replace(
                    "  - id: notices\n    plugin: matrix_e2ee\n    options: {}\n", clients,
                ).replace("workers: {}", "workers: {delivery_lease_seconds: 119}")

                with self.subTest(matrix=matrix_timeout, apprise=apprise_timeout, reverse=reverse):
                    with self.assertRaises(ConfigurationError) as raised:
                        parse_configuration(text, builtin_registry(), NamesOnlyEnvironment())

                    self.assertEqual(raised.exception.path, "workers.delivery_lease_seconds")

    def test_rejects_options_when_matrix_input_is_unknown_literal_or_nonserial(self) -> None:
        """Given untrusted options; When parsing; Then reject schema violations without values."""
        cases: tuple[tuple[dict[str, JsonValue], str], ...] = (
            ({"unknown": "private-literal"}, "unknown"),
            ({"access_token": "private-literal"}, "access_token"),
            ({"pickle_key": "private-literal"}, "pickle_key"),
            ({"homeserver": "https://private-literal.invalid"}, "homeserver"),
            ({"user_id": "@private-literal:invalid"}, "user_id"),
            ({"device_id": "private-literal"}, "device_id"),
            ({"access_token_env": "private-literal"}, "access_token_env"),
            ({"pickle_key_env": "${ENV:PRIVATE_LITERAL}"}, "pickle_key_env"),
            ({"max_concurrency": 2}, "max_concurrency"),
            ({"max_concurrency": True}, "max_concurrency"),
            ({"timeout_seconds": "30"}, "timeout_seconds"),
            ({"timeout_seconds": 0}, "timeout_seconds"),
        )
        for options, field in cases:
            with self.subTest(field=field, options=options):
                with self.assertRaises(ConfigurationError) as raised:
                    parse_configuration(matrix_text(options), builtin_registry(),
                                        NamesOnlyEnvironment())

                self.assertEqual(raised.exception.path, f"clients.0.options.{field}")
                self.assertNotIn("private-literal", str(raised.exception))
                self.assertNotIn("PRIVATE_LITERAL", str(raised.exception))

    def test_rejects_destination_when_room_specific_or_extra_keys_are_supplied(self) -> None:
        """Given an alternate destination shape; When parsing; Then retain the url_env contract."""
        for destination in (
            "{room_id_env: MATRIX_ROOM_ID}",
            "{url_env: MATRIX_ROOM_ID, room_id_env: MATRIX_ROOM_ID}",
            "{url_env: '!private-room:example.org'}",
        ):
            text = matrix_text().replace("\n      url_env: MATRIX_ROOM_ID", " " + destination)

            with self.subTest(destination=destination):
                with self.assertRaises(ConfigurationError) as raised:
                    parse_configuration(text, builtin_registry(), NamesOnlyEnvironment())

                self.assertEqual(raised.exception.path, "config.targets.0.destination")
                self.assertNotIn("private-room", str(raised.exception))

    def test_rejects_route_when_matrix_receives_untransformed_json(self) -> None:
        """Given JSON without text conversion; When parsing Matrix; Then reject the target kind."""
        text = matrix_text().replace(
            "    processors:\n      - plugin: json_to_text\n"
            '        options: {template: "{title}", missing_field: reject}', "    processors: []",
        )

        with self.assertRaises(ConfigurationError) as raised:
            parse_configuration(text, builtin_registry(), NamesOnlyEnvironment())

        self.assertEqual(raised.exception.path, "routes.0.target_ids.0")

    def test_exposes_schema_only_matrix_when_builtin_clients_are_enabled(self) -> None:
        """Given default builtins; When finding Matrix; Then expose the domain schema, not SDKs."""
        plugin = builtin_registry().get("clients", "matrix_e2ee")

        self.assertTrue(plugin.schema_only)
        self.assertIsNone(plugin.factory)
        self.assertIs(plugin.options_schema, MatrixOptions)
        self.assertIs(plugin_schemas.MatrixOptions, MatrixOptions)
        self.assertEqual(plugin.capabilities, ClientPluginCapabilities(frozenset({"text"})))

    def test_omits_matrix_when_client_schemas_are_disabled(self) -> None:
        """Given a caller-owned client registry; When parsing Matrix; Then require its binding."""
        registry = builtin_registry(include_client_schemas=False)

        with self.assertRaises(ConfigurationError) as raised:
            parse_configuration(matrix_text(), registry, NamesOnlyEnvironment())

        self.assertEqual(raised.exception.path, "clients.0.plugin")

    def test_preserves_custom_factory_when_supplied_client_schema_is_unrelated(self) -> None:
        """Given a custom factory; When parsing; Then honor its options without calling create."""
        registry = builtin_registry(include_client_schemas=False)
        registry.register("clients", "custom", PluginDescriptor(
            distribution_version="operator-build", capabilities=ClientPluginCapabilities(
                frozenset({"text", "json"}),
            ),
        ))
        text = MINIMAL.replace("plugin: apprise", "plugin: custom").replace(
            "options: {}", "options: {prefix: supplied}",
        ).replace("workers: {}", "workers: {delivery_lease_seconds: 1}")

        parsed = parse_configuration(text, registry, ENVIRONMENT)

        self.assertEqual(parsed.config.clients[0].options, {"prefix": "supplied"})
        self.assertEqual(registry.get("clients", "custom").distribution_version, "operator-build")
