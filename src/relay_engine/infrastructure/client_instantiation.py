from typing import assert_never

from pydantic import ValidationError

from relay_engine.contracts.client import Client
from relay_engine.contracts.plugins import (
    ClientPluginCapabilities,
    ProcessorPluginCapabilities,
    SourcePluginCapabilities,
)
from relay_engine.domain.client_options import ClientExecutionPolicy
from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.models import ClientCapabilities, JsonValue
from relay_engine.infrastructure.plugin_metadata import SUPPORTED_API_VERSION
from relay_engine.infrastructure.registry import Registry


def instantiate_client(
    registry: Registry, plugin_name: str, options: dict[str, JsonValue],
) -> Client:
    try:
        plugin = registry.get("clients", plugin_name)
    except ConfigurationError:
        raise SendError("permanent", code="client_unavailable") from None
    if (
        plugin.api_version != SUPPORTED_API_VERSION
        or not callable(plugin.factory) or plugin.schema_only
    ):
        raise SendError("permanent", code="client_incompatible") from None
    match plugin.capabilities:
        case ClientPluginCapabilities() as capabilities:
            try:
                validated = plugin.options_schema.model_validate(options)
            except ValidationError:
                raise SendError("permanent", code="client_incompatible") from None
            client = plugin.factory(validated)
            if not isinstance(client, Client):
                raise SendError("permanent", code="client_incompatible") from None
            try:
                actual_capabilities = client.capabilities
                policy = client.execution_policy
            except AttributeError:
                raise SendError("permanent", code="client_incompatible") from None
            if (
                not isinstance(actual_capabilities, ClientCapabilities)
                or not isinstance(policy, ClientExecutionPolicy)
                or not capabilities.accepted_content_kinds & actual_capabilities.content_kinds
            ):
                raise SendError("permanent", code="client_incompatible") from None
            return client
        case SourcePluginCapabilities() | ProcessorPluginCapabilities():
            raise SendError("permanent", code="client_incompatible") from None
        case unreachable:
            assert_never(unreachable)
