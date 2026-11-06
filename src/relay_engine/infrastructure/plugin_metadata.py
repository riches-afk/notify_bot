from dataclasses import dataclass
from typing import Final, assert_never

from pydantic import BaseModel

from relay_engine.contracts.plugins import (
    ClientPluginCapabilities,
    PluginCapabilities,
    ProcessorPluginCapabilities,
    SourcePluginCapabilities,
)
from relay_engine.domain.errors import ConfigurationError

SUPPORTED_API_VERSION: Final = 1


@dataclass(frozen=True, slots=True)
class PluginLocation:
    group: str
    name: str


@dataclass(frozen=True, slots=True)
class PluginMetadata:
    api_version: int
    distribution_version: str
    options_schema: type[BaseModel]
    capabilities: PluginCapabilities


def validate_plugin_metadata(metadata: PluginMetadata, location: PluginLocation) -> None:
    path = f"plugin.{location.group}.{location.name}"
    if type(metadata.api_version) is not int or metadata.api_version != SUPPORTED_API_VERSION:
        raise ConfigurationError(path, "unsupported plugin API version")
    if (
        not isinstance(metadata.distribution_version, str)
        or not metadata.distribution_version.strip()
    ):
        raise ConfigurationError(path, "distribution_version is required")
    if not isinstance(metadata.options_schema, type) or not issubclass(
        metadata.options_schema, BaseModel
    ):
        raise ConfigurationError(path, "options_schema must be a Pydantic model")
    if not isinstance(
        metadata.capabilities,
        (SourcePluginCapabilities, ProcessorPluginCapabilities, ClientPluginCapabilities),
    ):
        raise ConfigurationError(path, "invalid content capability metadata")
    match metadata.capabilities:
        case SourcePluginCapabilities(output_content_kinds=kinds):
            if location.group != "sources":
                _invalid_capability_group(location)
            _validate_content_kinds(kinds, path)
        case ProcessorPluginCapabilities(input_content_kinds=inputs, output_content_kinds=outputs):
            if location.group != "processors":
                _invalid_capability_group(location)
            _validate_content_kinds(inputs, path)
            _validate_content_kinds(outputs, path)
        case ClientPluginCapabilities(accepted_content_kinds=kinds):
            if location.group != "clients":
                _invalid_capability_group(location)
            _validate_content_kinds(kinds, path)
        case unreachable:
            assert_never(unreachable)


def _validate_content_kinds(kinds: frozenset[str], path: str) -> None:
    if (
        not isinstance(kinds, frozenset)
        or not kinds
        or any(kind not in {"text", "json"} for kind in kinds)
    ):
        raise ConfigurationError(path, "content capability kinds must be nonempty text/json sets")


def _invalid_capability_group(location: PluginLocation) -> None:
    raise ConfigurationError(
        f"plugin.{location.group}.{location.name}",
        "content capabilities do not match plugin group",
    )
