from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.dlq_config import dlq_storage_settings, read_dlq_configuration


class DlqConfigurationTests(TestCase):
    def test_loads_base_config_when_plugins_and_secret_variables_are_unavailable(self) -> None:
        """Given unknown plugins/missing secrets; When inspecting config; Then load base only."""
        text = """schema_version: 1
storage: {sqlite_path: './data/history.db', busy_timeout_ms: 41}
engine: {max_event_bytes: 100, max_batch_events: 2}
sources:
  - id: source
    plugin: uninstalled-source
    options: {headers: {Authorization: '${ENV:MISSING_SOURCE}'}}
clients:
  - {id: client, plugin: uninstalled-client, options: {sdk_specific: true}}
targets:
  - {id: target, client_id: client, destination: {url_env: MISSING_DESTINATION}}
routes:
  - id: route
    source_ids: [source]
    processors: [{plugin: uninstalled-processor}]
    target_ids: [target]
"""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(text, encoding="utf-8")
            with (
                patch("os.environ", {}),
                patch("importlib.metadata.entry_points", side_effect=AssertionError("discovery")),
            ):

                config = read_dlq_configuration(path)
                settings = dlq_storage_settings(config)

        self.assertEqual(config.sources[0].plugin, "uninstalled-source")
        self.assertEqual(settings.database, Path("data/history.db"))
        self.assertEqual((settings.busy_timeout_ms, settings.max_event_bytes,
                          settings.max_batch_events), (41, 100, 2))

    def test_uses_storage_defaults_when_only_schema_version_is_supplied(self) -> None:
        """Given minimal base YAML; When deriving settings; Then use shipped storage defaults."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text("schema_version: 1", encoding="utf-8")

            settings = dlq_storage_settings(read_dlq_configuration(path))

        self.assertEqual(settings.database, Path("data/relay.db"))
        self.assertEqual(settings.busy_timeout_ms, 5000)

    def test_sanitizes_failure_when_yaml_schema_or_storage_path_is_invalid(self) -> None:
        """Given invalid private input; When reading base config; Then report no input values."""
        texts = (
            "schema_version: 1\nschema_version: private-value",
            "schema_version: !!python/object:private-value {}",
            "schema_version: 1\nprivate-value: bad",
            "schema_version: private-value",
            "schema_version: 1\nstorage: {busy_timeout_ms: private-value}",
            "schema_version: 1\nstorage: {sqlite_path: ''}",
            "schema_version: 1\nstorage: {sqlite_path: '  '}",
            "schema_version: 1\nstorage: {sqlite_path: 'file:private-value?mode=rwc'}",
            "schema_version: 1\nstorage: {sqlite_path: ':memory:'}",
            'schema_version: 1\nstorage: {sqlite_path: "private-value\\0.db"}',
            "schema_version: 1\nstorage: {sqlite_path: '${ENV:private-value}'}",
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            for text in texts:
                path.write_text(text, encoding="utf-8")

                with self.subTest(text=text), self.assertRaises(ConfigurationError) as raised:
                    read_dlq_configuration(path)

                self.assertNotIn("private-value", str(raised.exception))

    def test_sanitizes_io_when_configuration_is_absent_directory_or_non_utf8(self) -> None:
        """Given unreadable config inputs; When reading; Then raise safe configuration errors."""
        with TemporaryDirectory() as directory:
            binary = Path(directory) / "private-value.yaml"
            binary.write_bytes(b"\xff")
            paths = (Path(directory) / "private-value-missing", Path(directory), binary)

            for path in paths:
                with self.subTest(path=path), self.assertRaises(ConfigurationError) as raised:
                    read_dlq_configuration(path)

                self.assertNotIn("private-value", str(raised.exception))
                self.assertNotIn(directory, str(raised.exception))
