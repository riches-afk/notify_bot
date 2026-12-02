import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.application.delivery_binding import DeliveryBindings
from relay_engine.application.matrix_credentials import (
    MatrixCredentialsContext,
    load_matrix_credentials,
)
from relay_engine.application.matrix_runtime import open_matrix_runtime_root
from relay_engine.application.network_runtime import preflight_network
from relay_engine.contracts.client import Client
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.delivery import DispatchSettings, TargetDispatchLimit
from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.matrix_storage import MatrixClientId, parse_matrix_client_id
from relay_engine.infrastructure.client_instantiation import instantiate_client
from relay_engine.infrastructure.config_schema import ClientConfig, RelayConfig
from relay_engine.infrastructure.delivery_config import validate_delivery_limits
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sdk_logging import SdkLoggingGuard


@dataclass(frozen=True, slots=True)
class ClientRuntime:
    clients: Mapping[str, Client]
    registry: Registry
    bindings: DeliveryBindings
    settings: DispatchSettings

    def __post_init__(self) -> None:
        object.__setattr__(self, "clients", MappingProxyType(dict(self.clients)))


@asynccontextmanager
async def open_client_runtime(
    config: RelayConfig, *, secrets: SecretProvider, registry: Registry | None = None,
    client_ids: tuple[str, ...] | None = None, settings: DispatchSettings | None = None,
    matrix_contexts: Mapping[MatrixClientId, MatrixCredentialsContext] | None = None,
) -> AsyncIterator[ClientRuntime]:
    """Own selected Clients after network preflight, without sending or destination preflight.

    Exit drains Clients in reverse order before the runner and logging guard;
    repeated cancellation cannot shorten the physical worker drain.
    """
    selected = _select_clients(config, client_ids)
    matrix_ids = frozenset(parse_matrix_client_id(client.id) for client in selected
                           if client.plugin == "matrix_e2ee")
    resources = AsyncExitStack()
    try:
        resources.enter_context(open_matrix_runtime_root(config, client_ids=matrix_ids))
        proxy = preflight_network(config, secrets=secrets, registry=registry)
        contexts = (load_matrix_credentials(config, client_ids=matrix_ids)
                    if matrix_contexts is None else matrix_contexts)
        validate_delivery_limits(config)
        limits = _settings(config) if settings is None else settings
        resources.enter_context(SdkLoggingGuard())
        runner = ExecutorBlockingSendRunner(limits.global_concurrency)
        resources.push_async_callback(runner.aclose)
        default_registry = registry is None
        if registry is None:
            from relay_engine.application.client_registry import client_registry

            registry = client_registry(secrets=secrets, runner=runner, proxy=proxy)
        clients: dict[str, Client] = {}
        for configured in selected:
            instance_registry = registry
            options = deepcopy(configured.options)
            if default_registry and configured.plugin == "matrix_e2ee":
                context = contexts[parse_matrix_client_id(configured.id)]
                instance_registry = client_registry(
                    secrets=context.secrets, runner=runner, discover=False,
                    proxy=proxy, matrix_context=context,
                )
                options = context.options.model_dump(mode="json")
            client = instantiate_client(instance_registry, configured.plugin, options)
            resources.push_async_callback(client.aclose)
            if limits.lease_seconds <= client.execution_policy.timeout_seconds + 5:
                raise ValueConstraintError(
                    "delivery lease must exceed client timeout plus 5 seconds",
                )
            clients[configured.id] = client
        yield ClientRuntime(clients, registry, DeliveryBindings(config, clients, registry), limits)
    finally:
        await _close(resources)


def _select_clients(
    config: RelayConfig, client_ids: tuple[str, ...] | None,
) -> tuple[ClientConfig, ...]:
    clients = {client.id: client for client in config.clients}
    if len(clients) != len(config.clients) or len({
        target.id for target in config.targets
    }) != len(config.targets):
        raise SendError("permanent", code="client_incompatible") from None
    if client_ids is None:
        return tuple(client for client in config.clients if client.enabled)
    if len(set(client_ids)) != len(client_ids) or not all(client_ids):
        raise SendError("permanent", code="client_unavailable") from None
    selected = []
    for identifier in client_ids:
        client = clients.get(identifier)
        if client is None or not client.enabled:
            raise SendError("permanent", code="client_unavailable") from None
        selected.append(client)
    return tuple(selected)


def _settings(config: RelayConfig) -> DispatchSettings:
    return DispatchSettings(
        global_concurrency=config.workers.dispatch_concurrency,
        lease_seconds=config.workers.delivery_lease_seconds,
        scan_interval_seconds=config.workers.dispatch_scan_interval_seconds,
        shutdown_grace_seconds=config.engine.shutdown_grace_seconds,
        client_rate_limits=config.workers.delivery_client_rate_limits,
        target_limits={identifier: TargetDispatchLimit(
            max_concurrency=limit.max_concurrency, rate_per_second=limit.rate_per_second,
        ) for identifier, limit in config.workers.delivery_target_limits.items()},
    )


async def _close(resources: AsyncExitStack) -> None:
    closing = asyncio.create_task(resources.aclose())
    settled = asyncio.gather(closing, return_exceptions=True)
    cancellation = None
    while not settled.done():
        try:
            await asyncio.shield(settled)
        except asyncio.CancelledError as interrupted:
            if cancellation is None:
                cancellation = interrupted
    settled.result()
    closing.result()
    if cancellation is not None:
        raise cancellation
