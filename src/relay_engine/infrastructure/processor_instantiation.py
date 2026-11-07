from typing import assert_never

from pydantic import ValidationError

from relay_engine.contracts.plugins import (
    ClientPluginCapabilities,
    ProcessorPluginCapabilities,
    SourcePluginCapabilities,
)
from relay_engine.contracts.processing import Processor
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.config_schema import ProcessorConfig
from relay_engine.infrastructure.registry import RegisteredPlugin, Registry


def _plugin(registry: Registry, group: str, name: str) -> RegisteredPlugin:
    try:
        return registry.get(group, name)
    except ConfigurationError:
        raise RoutingError("plugin_missing") from None


def instantiate_processor(
    registry: Registry, config: ProcessorConfig,
) -> tuple[Processor, ProcessorPluginCapabilities]:
    plugin = _plugin(registry, "processors", config.plugin)
    if plugin.factory is None:
        raise RoutingError("plugin_missing")
    match plugin.capabilities:
        case ProcessorPluginCapabilities() as capabilities:
            try:
                options = plugin.options_schema.model_validate(config.options)
            except ValidationError:
                raise RoutingError("plugin_incompatible") from None
            processor = plugin.factory(options)
            if not isinstance(processor, Processor):
                raise RoutingError("plugin_incompatible")
            return processor, capabilities
        case SourcePluginCapabilities() | ClientPluginCapabilities():
            raise RoutingError("plugin_incompatible")
        case unreachable:
            assert_never(unreachable)


def client_capabilities(registry: Registry, name: str) -> ClientPluginCapabilities:
    plugin = _plugin(registry, "clients", name)
    match plugin.capabilities:
        case ClientPluginCapabilities() as capabilities:
            return capabilities
        case SourcePluginCapabilities() | ProcessorPluginCapabilities():
            raise RoutingError("plugin_incompatible")
        case unreachable:
            assert_never(unreachable)
