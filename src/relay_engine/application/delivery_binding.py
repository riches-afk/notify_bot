from collections.abc import Mapping
from typing import assert_never

from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.contracts.client import Client
from relay_engine.contracts.plugins import (
    ClientPluginCapabilities,
    ProcessorPluginCapabilities,
    SourcePluginCapabilities,
)
from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import ContentKind
from relay_engine.domain.repository import DeliveryCandidate
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.config_schema import RelayConfig, TargetConfig
from relay_engine.infrastructure.plugin_metadata import SUPPORTED_API_VERSION
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.routing_snapshot import (
    RoutingClientIdentity,
    RoutingSnapshotPayload,
)
from relay_engine.infrastructure.routing_snapshot_reader import decode_routing_snapshot


class DeliveryBindings:
    def __init__(
        self, config: RelayConfig, clients: Mapping[str, Client], registry: Registry,
    ) -> None:
        self._clients = dict(clients)
        self._identities = {
            client.id: (client.enabled, client.plugin) for client in config.clients
        }
        self._targets = {target.id: target.model_copy(deep=True) for target in config.targets}
        if (
            len(self._identities) != len(config.clients)
            or len(self._targets) != len(config.targets)
        ):
            raise SendError("permanent", code="client_incompatible") from None
        self._registry = registry
        self._compiler = RoutingCompiler(registry)

    async def validate_candidate(
        self, candidate: DeliveryCandidate, snapshot: RoutingSnapshot | None,
    ) -> Client:
        history, payload = _history(snapshot)
        request = candidate.request
        route = next((route for route in payload.routes if route.id == request.route_id), None)
        target = next((item for item in payload.targets if item.id == request.target_id), None)
        if (
            candidate.config_hash != history.config_hash
            or route is None or not route.enabled or request.target_id not in route.target_ids
            or target is None or candidate.client_id != target.client_id
            or request.destination != target.destination
        ):
            raise SendError("permanent", code="snapshot_incompatible") from None
        identity = next(client for client in payload.clients if client.id == candidate.client_id)
        client, capabilities = self._bind(target, identity)
        if (
            request.content.kind not in capabilities.accepted_content_kinds
            or request.content.kind not in client.capabilities.content_kinds
        ):
            raise SendError("permanent", code="client_incompatible") from None
        await client.validate_destination({key: value for key, value in target.destination.items()})
        return client

    async def validate_routing_snapshot(self, snapshot: RoutingSnapshot | None) -> None:
        history, payload = _history(snapshot)
        identities = {identity.id: identity for identity in payload.clients}
        selected = {
            target_id for route in payload.routes if route.enabled for target_id in route.target_ids
        }
        bindings = {
            target.id: self._bind(target, identities[target.client_id])
            for target in payload.targets if target.id in selected
        }
        try:
            compiled = self._compiler.compile(history)
        except RoutingError as error:
            match error.code:
                case "plugin_incompatible":
                    raise SendError("permanent", code="client_incompatible") from None
                case (
                    "snapshot_missing" | "snapshot_incompatible" | "plugin_missing"
                    | "processor_input_kind" | "template_missing_field" | "processor_failed"
                ):
                    raise SendError("permanent", code="snapshot_incompatible") from None
                case unknown_error:
                    assert_never(unknown_error)
        routes = {route.id: route for route in payload.routes}
        validated: set[str] = set()
        for compiled_route in compiled.routes:
            route = routes[compiled_route.id]
            kinds: frozenset[ContentKind] | None = None
            if route.when.content_kind is not None:
                kinds = frozenset({route.when.content_kind})
            if route.when.json_field is not None:
                kinds = frozenset({"json"})
            if route.processors:
                plugin = self._registry.get("processors", route.processors[-1].plugin)
                match plugin.capabilities:
                    case ProcessorPluginCapabilities(output_content_kinds=outputs):
                        kinds = outputs
                    case SourcePluginCapabilities() | ClientPluginCapabilities():
                        raise SendError("permanent", code="client_incompatible") from None
                    case unreachable:
                        assert_never(unreachable)
            for target in compiled_route.targets:
                client, capabilities = bindings[target.id]
                if kinds is not None and (
                    not kinds <= capabilities.accepted_content_kinds
                    or not kinds <= client.capabilities.content_kinds
                ):
                    raise SendError("permanent", code="client_incompatible") from None
                if target.id not in validated:
                    await client.validate_destination(target.destination.copy())
                    validated.add(target.id)

    def _bind(
        self, target: TargetConfig, identity: RoutingClientIdentity,
    ) -> tuple[Client, ClientPluginCapabilities]:
        current_target = self._targets.get(target.id)
        current_identity = self._identities.get(identity.id)
        client = self._clients.get(identity.id)
        if current_target is None or current_identity is None or client is None:
            raise SendError("permanent", code="client_unavailable") from None
        enabled, plugin_name = current_identity
        if not enabled:
            raise SendError("permanent", code="client_unavailable") from None
        if (
            current_target.client_id != target.client_id
            or current_target.destination != target.destination or plugin_name != identity.plugin
        ):
            raise SendError("permanent", code="client_incompatible") from None
        try:
            plugin = self._registry.get("clients", identity.plugin)
        except ConfigurationError:
            raise SendError("permanent", code="client_unavailable") from None
        if (
            plugin.api_version != SUPPORTED_API_VERSION
            or plugin.factory is None or plugin.schema_only
        ):
            raise SendError("permanent", code="client_incompatible") from None
        match plugin.capabilities:
            case ClientPluginCapabilities() as capabilities:
                if not capabilities.accepted_content_kinds & client.capabilities.content_kinds:
                    raise SendError("permanent", code="client_incompatible") from None
                return client, capabilities
            case SourcePluginCapabilities() | ProcessorPluginCapabilities():
                raise SendError("permanent", code="client_incompatible") from None
            case unreachable:
                assert_never(unreachable)


def _history(
    snapshot: RoutingSnapshot | None,
) -> tuple[RoutingSnapshot, RoutingSnapshotPayload]:
    if snapshot is None:
        raise SendError("permanent", code="snapshot_incompatible") from None
    try:
        payload = decode_routing_snapshot(snapshot)
    except RoutingError:
        raise SendError("permanent", code="snapshot_incompatible") from None
    return snapshot, payload
