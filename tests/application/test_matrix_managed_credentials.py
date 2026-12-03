import os
from pathlib import Path
from unittest.mock import patch

from relay_engine.application.config_check import check_configuration, check_configuration_bundle
from relay_engine.application.matrix_credentials import load_matrix_credentials
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.registry import builtin_registry
from tests.application.matrix_credentials_fixture import ManagedMatrixCredentialsFixture


class MatrixManagedConfigurationTests(ManagedMatrixCredentialsFixture):
    def test_parses_without_files_when_managed_environment_names_are_absent(self) -> None:
        # Given
        self.text = self.text.replace(str(self.base), str(self.root / "missing"))
        # When
        with patch("pathlib.Path.open", side_effect=AssertionError("pure parse opened a file")):
            parsed = parse_configuration(self.text, builtin_registry(), {})
        # Then
        self.assertNotIn("crypto_store_path", parsed.config.clients[0].options)
        self.assertEqual(RelayConfig.model_validate(parsed.config.model_dump()), parsed.config)

    def test_rejects_root_when_declared_empty_root_is_missing(self) -> None:
        # Given
        self.text = f"schema_version: 1\nmatrix: {{base_path: {self.root / 'missing'}}}"
        self.write_config()
        # When / Then
        with self.assertRaises(ConfigurationError) as raised:
            check_configuration(self.config_path, environment={})
        self.assertEqual(raised.exception.path, "matrix.base_path")

    def test_rejects_ready_when_disabled_client_file_is_not_ready(self) -> None:
        # Given
        self.ready_files(phase="verifying")
        self.text = self.text.replace(
            "plugin: matrix_e2ee", "plugin: matrix_e2ee\n    enabled: false",
        )
        self.write_config()
        # When / Then
        with self.assertRaises(ConfigurationError) as raised:
            check_configuration(self.config_path, environment=self.environment)
        self.assertEqual(raised.exception.path, "matrix_credentials")

    def test_checks_empty_root_when_no_managed_children_or_clients_exist(self) -> None:
        # Given
        self.text = f"schema_version: 1\nmatrix: {{base_path: {self.base}}}"
        self.write_config()
        before = sorted(self.root.rglob("*"))
        # When
        with (
            patch("pathlib.Path.mkdir", side_effect=AssertionError("config check called mkdir")),
            patch("os.mkdir", side_effect=AssertionError("config check created a directory")),
            patch("sqlite3.connect", side_effect=AssertionError("config check opened SQLite")),
            patch("socket.socket.connect", side_effect=AssertionError("config check used network")),
            patch.dict("sys.modules", dict.fromkeys(("nio", "peewee", "vodozemac", "aiohttp"))),
        ):
            checked = check_configuration_bundle(self.config_path, environment={})
        # Then
        self.assertEqual(dict(checked.matrix_contexts), {})
        self.assertEqual(sorted(self.root.rglob("*")), before)

    def test_isolates_secrets_when_ambient_identity_conflicts_with_ready(self) -> None:
        # Given
        self.ready_files()
        self.write_config()
        environment = {name: "conflicting-ambient-value" for name in self.environment}
        environment["UNRELATED_SECRET"] = "unrelated-private-value"
        before = dict(os.environ)
        # When
        checked = check_configuration_bundle(self.config_path, environment=environment)
        context = checked.matrix_contexts[parse_matrix_client_id(self.client_id)]
        # Then
        self.assertEqual(context.secrets.get("MATRIX_HOMESERVER"), "https://matrix.example.org")
        self.assertEqual(context.secrets.get("MATRIX_USER_ID"), "@bot:example.org")
        self.assertEqual(context.secrets.get("MATRIX_DEVICE_ID"), "ENGINE")
        self.assertEqual(context.secrets.get("MATRIX_ACCESS_TOKEN"), "private-access-token")
        self.assertEqual(context.secrets.get("MATRIX_PICKLE_KEY"), "private-pickle-key-" * 3)
        self.assertEqual(context.secrets.get("MATRIX_ROOM_ID"), "!room:example.org")
        self.assertEqual(context.options.crypto_store_path, str(self.crypto))
        self.assertIsNone(context.required_room)
        with self.assertRaises(ValueConstraintError) as raised:
            context.secrets.get("UNRELATED_SECRET")
        self.assertNotIn("UNRELATED_SECRET", str(raised.exception))
        self.assertNotIn(environment["UNRELATED_SECRET"], str(raised.exception))
        self.assertEqual(dict(os.environ), before)
        for value in ("private-access-token", "private-pickle-key-", "!room:example.org",
                      "https://matrix.example.org", str(self.crypto)):
            self.assertNotIn(value, repr(context))
            self.assertNotIn(value, repr(checked))
            self.assertNotIn(value, checked.parsed.snapshot.rules_json)
            self.assertNotIn(value, checked.parsed.config.model_dump_json())

    def test_derives_absolute_binding_when_root_contains_relative_dot_components(self) -> None:
        # Given
        self.ready_files(schema_version=2)
        self.text = self.text.replace(str(self.base), "./managed/../managed")
        self.write_config()
        # When
        with patch("os.getcwd", return_value=str(self.root)):
            checked = check_configuration_bundle(self.config_path, environment={})
        # Then
        context = checked.matrix_contexts[parse_matrix_client_id(self.client_id)]
        self.assertEqual(context.options.crypto_store_path, str(self.crypto))
        self.assertIsNotNone(context.required_room)
        assert context.required_room is not None
        self.assertEqual(context.required_room.crypto_store_path, str(self.crypto))
        self.assertEqual(context.required_room.room_id, "!room:example.org")
        self.assertEqual(context.required_room.connection, context.ready.connection())

    def test_rejects_other_room_refs_when_ambient_room_is_valid(self) -> None:
        # Given
        self.text = self.text.replace(
            "routes:", f"  - id: other\n    client_id: '{self.client_id}'\n"
            "    destination: {url_env: OTHER_ROOM}\nroutes:",
        )
        self.write_config()
        for version in (1, 2):
            self.ready_files(schema_version=version)
            for ambient_room in ("!other:example.org", "!room:example.org"):
                with self.subTest(version=version, ambient_room=ambient_room):
                    # When / Then
                    with self.assertRaises(ConfigurationError) as raised:
                        check_configuration_bundle(self.config_path, environment={
                            "OTHER_ROOM": ambient_room, "MATRIX_ROOM_ID": "!ignored:example.org",
                        })
                    self.assertEqual(raised.exception.path, "targets.1.destination.url_env")

    def test_reuses_bound_room_when_an_alias_target_uses_the_supplied_ref(self) -> None:
        # Given
        self.text = self.text.replace(
            "routes:", f"  - id: other\n    client_id: '{self.client_id}'\n"
            "    destination: {url_env: MATRIX_ROOM_ID}\nroutes:",
        )
        self.write_config()
        for version in (1, 2):
            self.ready_files(schema_version=version)
            # When
            checked = check_configuration_bundle(self.config_path, environment={
                "MATRIX_ROOM_ID": "!ignored:example.org",
            })
            # Then
            context = checked.matrix_contexts[parse_matrix_client_id(self.client_id)]
            self.assertEqual(context.secrets.get("MATRIX_ROOM_ID"), "!room:example.org")

    def test_rejects_unknown_refs_when_historical_requests_have_ambient_values(self) -> None:
        # Given
        self.ready_files()
        self.write_config()
        with patch.dict(os.environ, {"HISTORICAL_ROOM": "!unexpected:example.org"}):
            context = check_configuration_bundle(self.config_path).matrix_contexts[
                parse_matrix_client_id(self.client_id)
            ]
            # When / Then
            with self.assertRaises(ValueConstraintError) as raised:
                context.secrets.get("HISTORICAL_ROOM")
        # Then
        self.assertNotIn("HISTORICAL_ROOM", str(raised.exception))
        self.assertNotIn("!unexpected:example.org", str(raised.exception))

    def test_retains_context_when_ready_file_changes_after_its_single_read(self) -> None:
        # Given
        self.ready_files()
        self.write_config()

        def read_then_invalidate(path: Path) -> MatrixReady:
            ready = read_matrix_credentials(path)
            path.write_bytes(b"invalidated after first protected read")
            return ready

        # When
        with patch("relay_engine.application.matrix_credentials.read_matrix_credentials",
                   side_effect=read_then_invalidate):
            checked = check_configuration_bundle(self.config_path, environment={})
        # Then
        context = checked.matrix_contexts[parse_matrix_client_id(self.client_id)]
        self.assertEqual(context.secrets.get("MATRIX_ACCESS_TOKEN"), "private-access-token")


class MatrixManagedSelectionTests(ManagedMatrixCredentialsFixture):
    def setUp(self) -> None:
        super().setUp()
        self.ready_files()
        self.text = self.text.replace("targets:", "  - id: '0'\n    plugin: matrix_e2ee\n"
                                      "    enabled: false\n    options: {}\ntargets:")
        self.text = self.text.replace("routes:", "  - id: second\n    client_id: '0'\n"
                                      "    destination: {url_env: MATRIX_ROOM_ID}\nroutes:")

    def test_loads_selected_only_when_another_registered_ready_file_is_missing(self) -> None:
        # Given
        parsed = parse_configuration(self.text, builtin_registry(), {})
        selected = parse_matrix_client_id(self.client_id)
        # When
        contexts = load_matrix_credentials(
            parsed.config, environment={}, client_ids=frozenset({selected}),
        )
        # Then
        self.assertEqual(tuple(contexts), (selected,))
        self.assertEqual(contexts[selected].ready.client_id, selected)

    def test_rejects_selection_when_requested_client_is_not_declared(self) -> None:
        # Given
        parsed = parse_configuration(self.text, builtin_registry(), {})
        # When / Then
        with self.assertRaises(ConfigurationError):
            load_matrix_credentials(
                parsed.config, client_ids=frozenset({parse_matrix_client_id("1")}),
            )

    def test_isolates_shared_references_when_clients_have_distinct_ready_identities(self) -> None:
        # Given
        second_store = self.base / "crypto" / "0"
        second_store.mkdir(mode=0o700)
        (second_store / "crypto.db").touch(mode=0o600)
        (second_store / "owner.lock").touch(mode=0o600)
        second_file = self.path.with_name("0.json")
        second_file.write_bytes(self.payload(
            client_id="0", target_id="second", user_id="@second:example.org",
            device_id="SECOND", access_token="second-private-token", schema_version=2,
            room_id="!second:example.org", crypto_store_path=str(second_store),
        ))
        second_file.chmod(0o600)
        second_file.with_name(".0.json.onboarding.lock").touch(mode=0o600)
        self.write_config()
        # When
        checked = check_configuration_bundle(self.config_path, environment={})
        # Then
        first = checked.matrix_contexts[parse_matrix_client_id(self.client_id)]
        second = checked.matrix_contexts[parse_matrix_client_id("0")]
        self.assertEqual(first.secrets.get("MATRIX_ACCESS_TOKEN"), "private-access-token")
        self.assertEqual(second.secrets.get("MATRIX_ACCESS_TOKEN"), "second-private-token")
        self.assertEqual(first.secrets.get("MATRIX_ROOM_ID"), "!room:example.org")
        self.assertEqual(second.secrets.get("MATRIX_ROOM_ID"), "!second:example.org")
        self.assertIsNone(first.required_room)
        self.assertIsNotNone(second.required_room)
        self.assertEqual(second.options.crypto_store_path, str(second_store))
