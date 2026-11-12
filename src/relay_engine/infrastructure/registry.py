import re
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Final, TypeVar

from pydantic import BaseModel

from relay_engine.contracts.plugins import (
    ClientPluginCapabilities,
    PluginAdapter,
    PluginCapabilities,
    PluginFactory,
    ProcessorPluginCapabilities,
    SourcePluginCapabilities,
)
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import ContentKind
from relay_engine.infrastructure.plugin_metadata import PluginLocation as PluginLocation
from relay_engine.infrastructure.plugin_metadata import PluginMetadata as PluginMetadata
from relay_engine.infrastructure.plugin_metadata import validate_plugin_metadata
from relay_engine.infrastructure.plugin_schemas import (
    AppriseOptions,
    CompactOptions,
    HttpOptions,
    JsonFieldOptions,
    JsonToTextOptions,
    KeywordOptions,
    MatrixOptions,
    PolymarketTop10Options,
    PrefixOptions,
    ReplaceOptions,
    WebSocketOptions,
)

PLUGIN_GROUPS: Final = {
    "sources": "relay_engine.sources",
    "processors": "relay_engine.processors",
    "clients": "relay_engine.clients",
}
PLUGIN_NAME: Final = re.compile(r"^[A-Za-z0-9_-]+$")
OptionsT = TypeVar("OptionsT", bound=BaseModel)
AdapterT = TypeVar("AdapterT", bound=PluginAdapter)


@dataclass(frozen=True, slots=True)
class RegisteredPlugin:
    group: str
    name: str
    api_version: int
    distribution_version: str
    options_schema: type[BaseModel]
    capabilities: PluginCapabilities
    factory: Callable[[BaseModel], PluginAdapter] | None
    schema_only: bool


@dataclass(frozen=True, slots=True)
class SchemaDescriptor:
    location: PluginLocation
    metadata: PluginMetadata


class Registry:
    def __init__(self) -> None:
        self._plugins: dict[tuple[str, str], RegisteredPlugin] = {}

    def register(
        self,
        group: str,
        name: str,
        factory: PluginFactory[OptionsT, AdapterT],
    ) -> None:
        normalized = _normalize_group(group)
        location = PluginLocation(normalized, name)
        metadata = PluginMetadata(
            factory.api_version,
            factory.distribution_version,
            factory.options_schema,
            factory.capabilities,
        )
        _validate_plugin_name(location)
        _validate_factory(factory, location, metadata)
        self._insert(
            RegisteredPlugin(
                group=location.group,
                name=location.name,
                api_version=metadata.api_version,
                distribution_version=metadata.distribution_version,
                options_schema=metadata.options_schema,
                capabilities=metadata.capabilities,
                factory=_factory_adapter(factory),
                schema_only=False,
            )
        )

    def register_schema(self, descriptor: SchemaDescriptor) -> None:
        location = PluginLocation(
            _normalize_group(descriptor.location.group), descriptor.location.name
        )
        _validate_plugin_name(location)
        validate_plugin_metadata(descriptor.metadata, location)
        self._insert(
            RegisteredPlugin(
                group=location.group,
                name=location.name,
                api_version=descriptor.metadata.api_version,
                distribution_version=descriptor.metadata.distribution_version,
                options_schema=descriptor.metadata.options_schema,
                capabilities=descriptor.metadata.capabilities,
                factory=None,
                schema_only=True,
            )
        )

    def get(self, group: str, name: str) -> RegisteredPlugin:
        normalized = _normalize_group(group)
        try:
            return self._plugins[(normalized, name)]
        except KeyError:
            raise ConfigurationError(
                f"plugin.{normalized}.{name}", "plugin is not registered"
            ) from None

    def _insert(self, plugin: RegisteredPlugin) -> None:
        key = plugin.group, plugin.name
        if key in self._plugins:
            raise ConfigurationError(f"plugin.{plugin.group}.{plugin.name}", "duplicate plugin")
        self._plugins[key] = plugin

    def discover(self) -> None:
        for short_group, entry_group in PLUGIN_GROUPS.items():
            for entry in entry_points(group=entry_group):
                try:
                    loaded = entry.load()
                except (ImportError, AttributeError):
                    raise ConfigurationError(
                        f"plugin.{short_group}.{entry.name}", "entry point could not be loaded"
                    ) from None
                if not isinstance(loaded, PluginFactory):
                    raise ConfigurationError(
                        f"plugin.{short_group}.{entry.name}", "entry point is not a plugin factory"
                    )
                self.register(short_group, entry.name, loaded)


def _normalize_group(group: str) -> str:
    for short_group, entry_group in PLUGIN_GROUPS.items():
        if group in {short_group, entry_group}:
            return short_group
    raise ConfigurationError("plugin.group", "unsupported entry point group")


def _validate_factory[OptionsT: BaseModel, AdapterT: PluginAdapter](
    factory: PluginFactory[OptionsT, AdapterT],
    location: PluginLocation,
    metadata: PluginMetadata,
) -> None:
    if not callable(factory.create):
        raise ConfigurationError(
            f"plugin.{location.group}.{location.name}", "invalid factory metadata"
        )
    validate_plugin_metadata(metadata, location)


def _validate_plugin_name(location: PluginLocation) -> None:
    if PLUGIN_NAME.fullmatch(location.name) is None:
        raise ConfigurationError(
            f"plugin.{location.group}", "invalid plugin name"
        )


def _factory_adapter[OptionsT: BaseModel, AdapterT: PluginAdapter](
    factory: PluginFactory[OptionsT, AdapterT],
) -> Callable[[BaseModel], PluginAdapter]:
    def create(config: BaseModel) -> PluginAdapter:
        options: OptionsT = factory.options_schema.model_validate(config.model_dump())
        return factory.create(options)

    return create


def builtin_registry(
    *, include_processor_schemas: bool = True, include_client_schemas: bool = True
) -> Registry:
    registry = Registry()
    text_json: frozenset[ContentKind] = frozenset({"text", "json"})
    text_only: frozenset[ContentKind] = frozenset({"text"})
    json_only: frozenset[ContentKind] = frozenset({"json"})
    schemas: tuple[tuple[str, str, type[BaseModel], PluginCapabilities], ...] = (
        ("sources", "http_json_poll", HttpOptions, SourcePluginCapabilities(text_json)),
        ("sources", "polymarket_top10", PolymarketTop10Options,
         SourcePluginCapabilities(text_only)),
        ("sources", "ws_json", WebSocketOptions, SourcePluginCapabilities(text_json)),
        (
            "processors",
            "keyword_filter",
            KeywordOptions,
            ProcessorPluginCapabilities(text_only, text_only),
        ),
        (
            "processors",
            "json_field_filter",
            JsonFieldOptions,
            ProcessorPluginCapabilities(json_only, json_only),
        ),
        (
            "processors",
            "text_replace",
            ReplaceOptions,
            ProcessorPluginCapabilities(text_only, text_only),
        ),
        (
            "processors",
            "json_to_text",
            JsonToTextOptions,
            ProcessorPluginCapabilities(json_only, text_only),
        ),
        (
            "processors",
            "text_prefix",
            PrefixOptions,
            ProcessorPluginCapabilities(text_only, text_only),
        ),
        (
            "processors",
            "json_compact",
            CompactOptions,
            ProcessorPluginCapabilities(json_only, text_only),
        ),
        ("clients", "apprise", AppriseOptions, ClientPluginCapabilities(text_json)),
        ("clients", "matrix_e2ee", MatrixOptions, ClientPluginCapabilities(text_only)),
    )
    for group, name, schema, capabilities in schemas:
        if group == "processors" and not include_processor_schemas:
            continue
        if group == "clients" and not include_client_schemas:
            continue
        registry.register_schema(
            SchemaDescriptor(
                PluginLocation(group, name),
                PluginMetadata(1, "relay-engine", schema, capabilities),
            )
        )
    return registry
