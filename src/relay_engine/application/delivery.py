from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from random import uniform
from time import monotonic as monotonic_clock

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.application.delivery_cleanup import drain
from relay_engine.application.delivery_dispatcher import DeliveryDispatcher, now_ms
from relay_engine.application.matrix_credentials import MatrixCredentialsContext
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.delivery import DispatchSettings
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.errors import SendError
from relay_engine.domain.matrix_storage import MatrixClientId
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox


@dataclass(frozen=True, slots=True)
class DeliverySession:
    repository: DeliveryRepository
    dispatcher: DeliveryDispatcher


def _jitter() -> float:
    return uniform(0.8, 1.2)


@asynccontextmanager
async def open_delivery(
    settings: SqliteSettings, *, config: RelayConfig, secrets: SecretProvider,
    retry_policy: DeliveryRetryPolicy | None = None,
    dispatch_settings: DispatchSettings | None = None, registry: Registry | None = None,
    clock: Callable[[], int] = now_ms, monotonic: Callable[[], float] = monotonic_clock,
    jitter: Callable[[], float] = _jitter,
    diagnostics: DiagnosticObserver | None = None,
    matrix_contexts: Mapping[MatrixClientId, MatrixCredentialsContext] | None = None,
) -> AsyncIterator[DeliverySession]:
    """Validate enabled destinations before opening SQLite; start no implicit run task.

    The caller owns run()/run_once(). Exit drains dispatcher work before SQLite,
    Clients, the blocking runner and the runtime's SDK logging guard are closed.
    """
    selected_retry = retry_policy if retry_policy is not None else DeliveryRetryPolicy(
        config.retry.delivery_max_attempts, config.retry.base_delay_seconds,
        config.retry.max_delay_seconds,
    )
    async with open_client_runtime(
        config, secrets=secrets, registry=registry, settings=dispatch_settings,
        matrix_contexts=matrix_contexts,
    ) as runtime:
        configured_ids = {client.id for client in config.clients}
        for target in config.targets:
            if target.client_id not in configured_ids:
                raise SendError("permanent", code="client_unavailable") from None
            client = runtime.clients.get(target.client_id)
            if client is not None:
                await client.validate_destination({key: value
                                                   for key, value in target.destination.items()})
        async with open_delivery_inbox(
            settings, retry_policy=selected_retry, clock=clock, jitter=jitter,
        ) as repository:
            dispatcher = DeliveryDispatcher(repository, runtime, clock=clock, monotonic=monotonic,
                                            diagnostics=diagnostics)
            try:
                yield DeliverySession(repository, dispatcher)
            finally:
                await drain(dispatcher.aclose())
