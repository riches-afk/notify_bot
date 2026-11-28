import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Final, Protocol, assert_never

import yaml
from pydantic import BaseModel, JsonValue, ValidationError

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.polymarket import validate_polymarket_policy
from relay_engine.infrastructure.config_schema import (
    RelayConfig,
    SourceConfig,
)
from relay_engine.infrastructure.delivery_config import validate_delivery_limits
from relay_engine.infrastructure.llm_config import require_llm_secret_references
from relay_engine.infrastructure.matrix_config import require_matrix_secret_references
from relay_engine.infrastructure.network_proxy import (
    require_proxy_secret_references,
    validate_proxy_bindings,
)
from relay_engine.infrastructure.plugin_schemas import (
    HttpOptions,
    PolymarketTop10Options,
    WebSocketOptions,
    is_secret_header,
)
from relay_engine.infrastructure.polymarket_llm_config import validate_polymarket_llm_node
from relay_engine.infrastructure.registry import (
    RegisteredPlugin,
    Registry,
)
from relay_engine.infrastructure.route_capabilities import validate_route_capabilities
from relay_engine.infrastructure.routing_snapshot import routing_snapshot_payload
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.infrastructure.yaml_loader import YamlDocument, load_yaml

LEASE_MARGIN_SECONDS: Final = 5


@dataclass(frozen=True, slots=True)
class ParsedConfiguration:
    config: RelayConfig
    snapshot: RoutingSnapshot


class _Identified(Protocol):
    id: str


def parse_configuration(
    text: str,
    registry: Registry,
    environment: Mapping[str, str] | None = None,
) -> ParsedConfiguration:
    failure: ConfigurationError | None = None
    try:
        raw: YamlDocument = load_yaml(text)
    except yaml.YAMLError:
        failure = ConfigurationError("yaml", "invalid or unsafe YAML")
    except ConfigurationError as error:
        failure = ConfigurationError(error.path, error.reason)
    if failure is not None:
        raise failure
    _validate_env_references(raw)
    try:
        config = RelayConfig.model_validate(raw)
    except ValidationError as error:
        failure = _validation_error("config", error)
    if failure is not None:
        raise failure
    validate_proxy_bindings(config)
    resolver = SecretResolver(environment)
    require_proxy_secret_references(config.network.proxy, resolver)
    config = _normalize_plugins(config, registry, resolver)
    _validate_references(config)
    validate_delivery_limits(config)
    validate_route_capabilities(config, registry)
    _validate_secret_references(config, resolver)
    _validate_lease(config)
    return ParsedConfiguration(config, _snapshot(config))


def _normalize_plugins(
    config: RelayConfig, registry: Registry, resolver: SecretResolver
) -> RelayConfig:
    sources = []
    for index, source in enumerate(config.sources):
        plugin = _plugin(
            registry,
            PluginReference("sources", source.plugin, f"sources.{index}.plugin"),
        )
        options = _validate_options(
            plugin.options_schema, source.options, f"sources.{index}.options"
        )
        _validate_source_options(source, options, index)
        match options:
            case PolymarketTop10Options(llm_summary=summary) if source.enabled and summary.enabled:
                validate_polymarket_llm_node(config, summary, index)
        _require_source_secret_references(options, resolver, index)
        sources.append(source.model_copy(update={"options": _normalized_options(options)}))
    clients = []
    for index, client in enumerate(config.clients):
        plugin = _plugin(
            registry,
            PluginReference("clients", client.plugin, f"clients.{index}.plugin"),
        )
        options = _validate_options(
            plugin.options_schema, client.options, f"clients.{index}.options"
        )
        require_matrix_secret_references(options, resolver, index)
        clients.append(client.model_copy(update={"options": _normalized_options(options)}))
    routes = []
    for route_index, route in enumerate(config.routes):
        processors = []
        for processor_index, processor in enumerate(route.processors):
            path = f"routes.{route_index}.processors.{processor_index}"
            plugin = _plugin(
                registry,
                PluginReference("processors", processor.plugin, f"{path}.plugin"),
            )
            options = _validate_options(plugin.options_schema, processor.options, f"{path}.options")
            processors.append(
                processor.model_copy(update={"options": _normalized_options(options)})
            )
        routes.append(route.model_copy(update={"processors": tuple(processors)}))
    return config.model_copy(update={
        "sources": tuple(sources), "clients": tuple(clients), "routes": tuple(routes),
    })


def _normalized_options(options: BaseModel) -> dict[str, JsonValue]:
    normalized: dict[str, JsonValue] = options.model_dump(mode="json")
    return normalized


@dataclass(frozen=True, slots=True)
class PluginReference:
    group: str
    name: str
    path: str


def _plugin(registry: Registry, reference: PluginReference) -> RegisteredPlugin:
    try:
        return registry.get(reference.group, reference.name)
    except ConfigurationError:
        raise ConfigurationError(reference.path, "plugin is not registered") from None


def _validate_options(
    schema: type[BaseModel], options: dict[str, JsonValue], path: str
) -> BaseModel:
    try:
        return schema.model_validate(options)
    except ValidationError as error:
        raise _validation_error(path, error) from None


def _validate_source_options(source: SourceConfig, options: BaseModel, index: int) -> None:
    if source.plugin == "polymarket_top10":
        validate_polymarket_policy(source.interval_seconds)
    match options:
        case HttpOptions(external_id_path=external_id_path):
            _require_external_id(source, external_id_path, index)
        case WebSocketOptions(external_id_path=external_id_path):
            _require_external_id(source, external_id_path, index)
        case _:
            return


def _require_external_id(source: SourceConfig, path: str | None, index: int) -> None:
    if source.dedup.mode == "external_id" and path is None:
        raise ConfigurationError(
            f"sources.{index}.options.external_id_path", "required by external_id dedup"
        )


def _require_source_secret_references(
    options: BaseModel, resolver: SecretResolver, index: int
) -> None:
    match options:
        case HttpOptions(headers=headers) | WebSocketOptions(headers=headers):
            for name, value in headers.items():
                if is_secret_header(name):
                    path = f"sources.{index}.options.headers.{name}"
                    resolver.require(resolver.reference(value, path), path)
        case _:
            return


def _validate_references(config: RelayConfig) -> None:
    _require_unique_ids(config.sources, "sources")
    _require_unique_ids(config.clients, "clients")
    _require_unique_ids(config.targets, "targets")
    _require_unique_ids(config.routes, "routes")
    client_ids = {client.id for client in config.clients}
    target_ids = {target.id for target in config.targets}
    source_ids = {source.id for source in config.sources}
    for index, target in enumerate(config.targets):
        if target.client_id not in client_ids:
            raise ConfigurationError(f"targets.{index}.client_id", "unknown client id")
    for index, route in enumerate(config.routes):
        _require_unique_references(route.source_ids, f"routes.{index}.source_ids")
        _require_unique_references(route.target_ids, f"routes.{index}.target_ids")
        if any(source_id not in source_ids for source_id in route.source_ids):
            raise ConfigurationError(f"routes.{index}.source_ids", "unknown source id")
        if any(target_id not in target_ids for target_id in route.target_ids):
            raise ConfigurationError(f"routes.{index}.target_ids", "unknown target id")


def _require_unique_ids(items: tuple[_Identified, ...], path: str) -> None:
    identifiers = [item.id for item in items]
    if len(set(identifiers)) != len(identifiers):
        raise ConfigurationError(path, "duplicate id")


def _require_unique_references(references: tuple[str, ...], path: str) -> None:
    if len(set(references)) != len(references):
        raise ConfigurationError(path, "duplicate reference")


def _validate_secret_references(config: RelayConfig, resolver: SecretResolver) -> None:
    for index, target in enumerate(config.targets):
        name = target.destination["url_env"]
        path = f"targets.{index}.destination.url_env"
        resolver.require(resolver.reference(f"${{ENV:{name}}}", path), path)
    require_llm_secret_references(config.llm, resolver)


def _validate_lease(config: RelayConfig) -> None:
    transport_timeouts: list[int] = []
    for client in config.clients:
        if client.plugin in {"apprise", "matrix_e2ee"}:
            timeout = client.options.get("timeout_seconds", 15)
            if type(timeout) is int:
                transport_timeouts.append(timeout)
    required_lease = max(transport_timeouts, default=0) + LEASE_MARGIN_SECONDS
    if transport_timeouts and config.workers.delivery_lease_seconds <= required_lease:
        raise ConfigurationError(
            "workers.delivery_lease_seconds", "must exceed timeout plus margin"
        )


def _validate_env_references(value: JsonValue, path: tuple[str, ...] = ()) -> None:
    match value:
        case dict():
            for key, child in value.items():
                _validate_env_references(child, (*path, key))
        case list():
            for index, child in enumerate(value):
                _validate_env_references(child, (*path, str(index)))
        case str() if "${" in value:
            secret_header = (
                len(path) == 5
                and path[0] == "sources"
                and path[2:4] == ("options", "headers")
                and is_secret_header(path[4])
            )
            if not secret_header:
                safe_path = "llm" if path[:1] == ("llm",) else ".".join(path)
                raise ConfigurationError(safe_path, "ENV references are not allowed here")
        case str() | int() | float() | bool() | None:
            return
        case unreachable:
            assert_never(unreachable)


def _snapshot(config: RelayConfig) -> RoutingSnapshot:
    payload = routing_snapshot_payload(config).model_dump(mode="json")
    rules_json = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return RoutingSnapshot(sha256(rules_json.encode("utf-8")).hexdigest(), rules_json)


def _validation_error(prefix: str, error: ValidationError) -> ConfigurationError:
    item = error.errors(include_input=False)[0]
    if prefix == "config" and item["loc"][:1] == ("llm",):
        return ConfigurationError("config.llm", "invalid value")
    path = ".".join(str(part) for part in item["loc"])
    return ConfigurationError(f"{prefix}.{path}".rstrip("."), "invalid value")


def load_configuration(
    path: Path, registry: Registry, environment: Mapping[str, str] | None = None,
) -> ParsedConfiguration:
    if not path.is_file():
        raise ConfigurationError("config", "configuration file does not exist or is not a file")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ConfigurationError("config", "configuration file could not be read") from None
    return parse_configuration(text, registry, os.environ if environment is None else environment)
