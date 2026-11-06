from relay_engine.contracts.plugins import (
    ClientPluginCapabilities,
    SourcePluginCapabilities,
)
from relay_engine.infrastructure.plugin_metadata import PluginLocation, PluginMetadata
from relay_engine.infrastructure.plugin_schemas import AppriseOptions, HttpOptions
from relay_engine.infrastructure.registry import (
    Registry,
    SchemaDescriptor,
    builtin_registry,
)


def registry_with_text_only_client() -> Registry:
    registry = builtin_registry()
    registry.register_schema(
        SchemaDescriptor(
            PluginLocation("clients", "text_only"),
            PluginMetadata(
                1,
                "test",
                AppriseOptions,
                ClientPluginCapabilities(frozenset({"text"})),
            ),
        )
    )
    return registry


def registry_with_text_only_http_source() -> Registry:
    registry = builtin_registry()
    registry.register_schema(
        SchemaDescriptor(
            PluginLocation("sources", "text_http"),
            PluginMetadata(
                1,
                "test",
                HttpOptions,
                SourcePluginCapabilities(frozenset({"text"})),
            ),
        )
    )
    return registry


def add_text_target(text: str) -> str:
    return (
        text.replace(
            "  - id: notices\n    plugin: apprise\n    options: {}",
            "  - id: notices\n    plugin: apprise\n    options: {}\n"
            "  - id: text_notices\n    plugin: text_only\n    options: {}",
        )
        .replace(
            "routes:\n",
            "  - id: plain\n    client_id: text_notices\n    destination:\n"
            "      url_env: FEISHU_APPRISE_URL\nroutes:\n",
        )
        .replace("target_ids: [alerts]", "target_ids: [alerts, plain]")
    )
