from dataclasses import dataclass
from importlib.metadata import EntryPoint
from typing import Never
from unittest import TestCase
from unittest.mock import patch

from pydantic import BaseModel, ConfigDict

from relay_engine.contracts.plugins import (
    ClientPluginCapabilities,
    PluginCapabilities,
    ProcessorPluginCapabilities,
    SourcePluginCapabilities,
)
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.registry import Registry, builtin_registry


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    prefix: str = ""


@dataclass(frozen=True, slots=True)
class PluginDescriptor:
    api_version: int = 1
    distribution_version: str = "1.0"
    options_schema: type[Options] = Options
    capabilities: PluginCapabilities = ProcessorPluginCapabilities(
        frozenset({"text"}), frozenset({"text"})
    )

    def create(self, options: Options) -> Never:
        raise AssertionError("config discovery must never call create")


class RegistryTests(TestCase):
    def test_discovers_plugin_when_entry_point_has_a_descriptor(self) -> None:
        """Given a trusted entry point; When discovering; Then register without creating it."""
        registry = Registry()
        entry = EntryPoint(
            name="custom", value="trusted:descriptor", group="relay_engine.processors"
        )

        with (
            patch(
                "relay_engine.infrastructure.registry.entry_points",
                side_effect=((), (entry,), ()),
            ),
            patch.object(EntryPoint, "load", return_value=PluginDescriptor()),
        ):
            registry.discover()

        self.assertIs(registry.get("processors", "custom").options_schema, Options)

    def test_rejects_plugin_when_duplicate_or_api_is_invalid(self) -> None:
        """Given existing names/API versions; When registering; Then fail explicitly."""
        registry = Registry()
        registry.register("processors", "custom", PluginDescriptor())

        for descriptor in (PluginDescriptor(), PluginDescriptor(api_version=2)):
            with self.subTest(descriptor=descriptor), self.assertRaises(ConfigurationError):
                registry.register("processors", "custom", descriptor)

    def test_rejects_discovery_when_loaded_object_is_not_a_factory(self) -> None:
        """Given invalid entry-point exports; When discovering; Then reject inert metadata."""
        entry = EntryPoint(name="bad", value="trusted:bad", group="relay_engine.sources")
        for loaded in (
            42,
            Options,
            type(
                "Bad",
                (),
                {
                    "api_version": 1,
                    "distribution_version": "1",
                    "options_schema": Options,
                    "create": "not-callable",
                },
            )(),
            type(
                "BadCapabilities",
                (),
                {
                    "api_version": 1,
                    "distribution_version": "1",
                    "options_schema": Options,
                    "capabilities": "text",
                    "create": lambda self, options: None,
                },
            )(),
        ):
            with (
                self.subTest(loaded=loaded),
                self.assertRaises(ConfigurationError),
                patch(
                    "relay_engine.infrastructure.registry.entry_points",
                    return_value=(entry,),
                ),
                patch.object(EntryPoint, "load", return_value=loaded),
            ):
                Registry().discover()

    def test_has_schema_only_builtins_when_registry_is_created(self) -> None:
        """Given Phase 1; When building a registry; Then expose schemas without adapters."""
        registry = builtin_registry()

        descriptor = registry.get("clients", "apprise")

        self.assertTrue(descriptor.schema_only)
        self.assertEqual(
            descriptor.capabilities,
            ClientPluginCapabilities(frozenset({"text", "json"})),
        )

    def test_rejects_plugin_when_capability_metadata_is_incomplete_or_wrong_for_group(self) -> None:
        """Given invalid capability declarations; When registering; Then reject metadata."""
        registry = Registry()
        invalid: tuple[PluginCapabilities, ...] = (
            ProcessorPluginCapabilities(frozenset(), frozenset({"text"})),
            ProcessorPluginCapabilities(frozenset({"text"}), frozenset()),
            SourcePluginCapabilities(frozenset({"json"})),
        )

        for index, capabilities in enumerate(invalid):
            with self.subTest(capabilities=capabilities), self.assertRaises(ConfigurationError):
                registry.register(
                    "processors",
                    f"custom-{index}",
                    PluginDescriptor(capabilities=capabilities),
                )
