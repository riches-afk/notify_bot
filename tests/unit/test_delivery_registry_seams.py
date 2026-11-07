from importlib.metadata import EntryPoint
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from relay_engine.application.processor_registry import processor_registry
from relay_engine.contracts.client import Client
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import Registry, builtin_registry
from tests.unit.client_execution_fixture import FakeClientFactory
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class DeliveryRegistrySeamTests(TestCase):
    def test_retains_schema_client_when_registry_defaults_are_used(self) -> None:
        """Given default registry construction; When looking up Apprise; Then keep schema-only."""
        for registry in (builtin_registry(), processor_registry(discover=False)):
            with self.subTest(registry=registry):
                plugin = registry.get("clients", "apprise")

                self.assertTrue(plugin.schema_only)
                self.assertIsNone(plugin.factory)

    def test_omits_only_client_when_builtin_client_schemas_are_disabled(self) -> None:
        """Given an explicit opt-out; When building builtins; Then retain sources/processors."""
        registry = builtin_registry(include_client_schemas=False)

        with self.assertRaises(ConfigurationError):
            registry.get("clients", "apprise")

        self.assertTrue(registry.get("sources", "http_json_poll").schema_only)
        self.assertTrue(registry.get("processors", "text_prefix").schema_only)

    def test_registers_client_when_schema_slot_is_deliberately_omitted(self) -> None:
        """Given the executable seam; When binding a client; Then retain executable processors."""
        registry = processor_registry(discover=False, include_client_schemas=False)

        registry.register("clients", "apprise", FakeClientFactory())

        self.assertFalse(registry.get("clients", "apprise").schema_only)
        self.assertIsNotNone(registry.get("processors", "text_prefix").factory)
        self.assertIsNone(registry.get("sources", "http_json_poll").factory)

    def test_rejects_duplicate_when_schema_default_or_factory_already_occupies_name(self) -> None:
        """Given an occupied client name; When registering again; Then preserve duplicate errors."""
        bound = processor_registry(discover=False, include_client_schemas=False)
        bound.register("clients", "apprise", FakeClientFactory())
        for registry in (builtin_registry(), processor_registry(discover=False), bound):
            with self.subTest(registry=registry), self.assertRaises(ConfigurationError):
                registry.register("clients", "apprise", FakeClientFactory())

    def test_preserves_normalization_when_client_factory_is_bound(self) -> None:
        """Given schema and execution registries; When parsing; Then preserve effective config."""
        registry = processor_registry(discover=False, include_client_schemas=False)
        registry.register("clients", "apprise", FakeClientFactory())
        text = MINIMAL.replace("options: {}", 'options: {timeout_seconds: "30"}')
        expected = parse_configuration(text, builtin_registry(), ENVIRONMENT)

        actual = parse_configuration(text, registry, ENVIRONMENT)

        self.assertEqual(actual, expected)

    def test_discovers_once_when_bound_registry_is_explicitly_discovered(self) -> None:
        """Given bound builtins then a trusted entry point; When discovering once; Then add it."""
        entry = EntryPoint(name="custom", value="trusted:factory", group="relay_engine.clients")
        with patch.object(Registry, "discover") as automatic:
            registry = processor_registry(discover=False, include_client_schemas=False)
        automatic.assert_not_called()
        registry.register("clients", "apprise", FakeClientFactory())

        with (
            patch("relay_engine.infrastructure.registry.entry_points",
                  side_effect=((), (), (entry,))),
            patch.object(EntryPoint, "load", return_value=FakeClientFactory()) as load,
        ):
            registry.discover()

        load.assert_called_once_with()
        self.assertFalse(registry.get("clients", "custom").schema_only)


class DeliveryRegistryUsageTests(IsolatedAsyncioTestCase):
    async def test_narrows_client_when_registered_factory_is_invoked(self) -> None:
        """Given a structural factory; When invoking it; Then narrow and use the Client port."""
        registry = processor_registry(discover=False, include_client_schemas=False)
        registry.register("clients", "apprise", FakeClientFactory())
        plugin = registry.get("clients", "apprise")
        assert plugin.factory is not None

        adapter = plugin.factory(plugin.options_schema.model_validate({"timeout_seconds": "9"}))

        self.assertIsInstance(adapter, Client)
        if not isinstance(adapter, Client):
            self.fail("factory did not return a Client")
        self.assertEqual(adapter.execution_policy.timeout_seconds, 9)
        await adapter.validate_destination({"url_env": "TEST_DESTINATION"})
        await adapter.aclose()
