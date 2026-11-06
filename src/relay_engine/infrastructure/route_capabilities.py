from typing import assert_never

from pydantic import ValidationError

from relay_engine.contracts.plugins import (
    ClientPluginCapabilities,
    ProcessorPluginCapabilities,
    SourcePluginCapabilities,
)
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import ContentKind
from relay_engine.infrastructure import plugin_schemas
from relay_engine.infrastructure.config_schema import (
    RelayConfig,
    RouteCondition,
    SourceConfig,
)
from relay_engine.infrastructure.plugin_schemas import HttpOptions, WebSocketOptions
from relay_engine.infrastructure.registry import RegisteredPlugin, Registry


def validate_route_capabilities(config: RelayConfig, registry: Registry) -> None:
    source_by_id = {source.id: source for source in config.sources}
    source_index_by_id = {source.id: index for index, source in enumerate(config.sources)}
    client_by_id = {client.id: client for client in config.clients}
    target_by_id = {target.id: target for target in config.targets}

    for route_index, route in enumerate(config.routes):
        if not route.enabled:
            continue
        for source_id in route.source_ids:
            source = source_by_id[source_id]
            source_plugin = registry.get("sources", source.plugin)
            kinds = _source_kinds(source, source_plugin, source_index_by_id[source_id])
            kinds = _route_filter_kinds(kinds, route.when, route_index)
            for processor_index, processor in enumerate(route.processors):
                plugin = registry.get("processors", processor.plugin)
                kinds = _processor_output_kinds(
                    kinds, plugin, f"routes.{route_index}.processors.{processor_index}"
                )
            for target_index, target_id in enumerate(route.target_ids):
                target = target_by_id[target_id]
                client = client_by_id[target.client_id]
                plugin = registry.get("clients", client.plugin)
                _require_target_kinds(
                    kinds, plugin, f"routes.{route_index}.target_ids.{target_index}"
                )


def _source_kinds(
    source: SourceConfig, plugin: RegisteredPlugin, source_index: int
) -> frozenset[ContentKind]:
    match plugin.capabilities:
        case SourcePluginCapabilities(output_content_kinds=outputs):
            configured = _configured_source_kind(source, plugin, source_index)
            if configured is None:
                return outputs
            if configured not in outputs:
                raise ConfigurationError(
                    f"sources.{source_index}.options.content_kind",
                    "configured content kind is not supported by the source plugin",
                )
            return frozenset({configured})
        case ProcessorPluginCapabilities() | ClientPluginCapabilities():
            raise ConfigurationError(
                f"sources.{source_index}.plugin", "source plugin has incompatible capabilities"
            )
        case unreachable:
            assert_never(unreachable)


def _configured_source_kind(
    source: SourceConfig, plugin: RegisteredPlugin, source_index: int
) -> ContentKind | None:
    match plugin.options_schema:
        case plugin_schemas.HttpOptions:
            return _validated_source_kind(HttpOptions, source, source_index)
        case plugin_schemas.WebSocketOptions:
            return _validated_source_kind(WebSocketOptions, source, source_index)
        case _:
            return None


def _validated_source_kind(
    schema: type[HttpOptions] | type[WebSocketOptions],
    source: SourceConfig,
    source_index: int,
) -> ContentKind:
    try:
        options = schema.model_validate(source.options)
    except ValidationError as error:
        field = error.errors(include_input=False)[0]["loc"][0]
        raise ConfigurationError(
            f"sources.{source_index}.options.{field}", "invalid value"
        ) from None
    return options.content_kind


def _route_filter_kinds(
    kinds: frozenset[ContentKind],
    condition: RouteCondition,
    route_index: int,
) -> frozenset[ContentKind]:
    filtered = kinds
    if condition.content_kind is not None:
        if condition.content_kind not in filtered:
            raise ConfigurationError(
                f"routes.{route_index}.when.content_kind",
                "source cannot produce the filtered content kind",
            )
        filtered = frozenset({condition.content_kind})
    if condition.json_field is not None:
        if "json" not in filtered:
            raise ConfigurationError(
                f"routes.{route_index}.when.json_field",
                "JSON field filter requires JSON source content",
            )
        filtered = frozenset({"json"})
    return filtered


def _processor_output_kinds(
    kinds: frozenset[ContentKind],
    plugin: RegisteredPlugin,
    path: str,
) -> frozenset[ContentKind]:
    match plugin.capabilities:
        case ProcessorPluginCapabilities(input_content_kinds=inputs, output_content_kinds=outputs):
            if not kinds <= inputs:
                raise ConfigurationError(
                    path, "processor does not accept every possible input kind"
                )
            return outputs
        case SourcePluginCapabilities() | ClientPluginCapabilities():
            raise ConfigurationError(path, "processor plugin has incompatible capabilities")
        case unreachable:
            assert_never(unreachable)


def _require_target_kinds(
    kinds: frozenset[ContentKind],
    plugin: RegisteredPlugin,
    path: str,
) -> None:
    match plugin.capabilities:
        case ClientPluginCapabilities(accepted_content_kinds=accepted):
            if not kinds <= accepted:
                raise ConfigurationError(path, "target client does not accept every output kind")
        case SourcePluginCapabilities() | ProcessorPluginCapabilities():
            raise ConfigurationError(path, "target plugin has incompatible capabilities")
        case unreachable:
            assert_never(unreachable)
