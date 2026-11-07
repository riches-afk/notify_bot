from unittest import TestCase
from unittest.mock import patch

from relay_engine.application.processor_registry import processor_registry
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.processing.factories import TEXT_PREFIX_FACTORY
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class ProcessorRegistryTests(TestCase):
    def test_preserves_snapshot_when_execution_registry_replaces_schema_descriptors(self) -> None:
        """Given schema and executable registries; When normalizing; Then hashes stay equal."""
        schema = builtin_registry()
        executable = processor_registry(discover=False)

        expected = parse_configuration(MINIMAL, schema, ENVIRONMENT)
        actual = parse_configuration(MINIMAL, executable, ENVIRONMENT)

        self.assertEqual(actual, expected)
        self.assertIsNone(executable.get("sources", "http_json_poll").factory)
        self.assertIsNone(executable.get("clients", "apprise").factory)
        for name in (
            "keyword_filter", "json_field_filter", "text_replace", "json_to_text",
            "text_prefix", "json_compact",
        ):
            self.assertIsNotNone(executable.get("processors", name).factory)
            self.assertIsNone(schema.get("processors", name).factory)

    def test_rejects_duplicate_when_processor_name_is_registered_again(self) -> None:
        """Given executable builtins; When registering a duplicate; Then protection remains."""
        registry = processor_registry(discover=False)

        with self.assertRaises(ConfigurationError):
            registry.register("processors", "text_prefix", TEXT_PREFIX_FACTORY)

    def test_discovers_trusted_plugins_when_enabled_by_default(self) -> None:
        """Given discovery is enabled; When creating the registry; Then discover once."""
        with patch.object(Registry, "discover") as discover:
            processor_registry()

        discover.assert_called_once_with()
