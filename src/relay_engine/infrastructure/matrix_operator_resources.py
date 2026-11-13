import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.matrix_api import AsyncClientConfig
from relay_engine.infrastructure.matrix_lifecycle import MatrixResources, drain_matrix_task
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_state import MatrixState
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient, MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy


@dataclass(frozen=True, slots=True)
class MatrixOperatorSettings:
    options: MatrixOptions = field(repr=False)
    connection: MatrixConnection = field(repr=False)
    proxy: Socks5Proxy | None = field(default=None, repr=False)


@asynccontextmanager
async def operator_deadline(seconds: int) -> AsyncIterator[None]:
    deadline = asyncio.timeout(seconds)
    try:
        async with deadline:
            yield
    except TimeoutError:
        if not deadline.expired():
            raise
        raise MatrixSessionError("transient") from None


@asynccontextmanager
async def operator_client(
    settings: MatrixOperatorSettings, room_id: str, state: MatrixState | None = None,
) -> AsyncIterator[GuardedMatrixClient]:
    with matrix_logging_scope():
        connection = settings.connection
        resources = MatrixResources(state) if state is not None else None
        client: GuardedMatrixClient | None = None
        try:
            async def save_account() -> None:
                assert state is not None and client is not None and client.olm is not None
                state.attach_store().save_account(client.olm.account)

            sdk_config = AsyncClientConfig(store=None, encryption_enabled=False)
            if state is not None:
                sdk_config = AsyncClientConfig(
                    store=state.store_factory, store_name="crypto.db",
                    pickle_key=connection.pickle_key, encryption_enabled=True,
                    store_sync_tokens=True,
                )
            policy = MatrixTransportPolicy(
                room_id, save_account=save_account if state is not None else None,
            )
            client = GuardedMatrixClient(MatrixTransportConfig(
                connection, settings.options.timeout_seconds,
                store_path=settings.options.crypto_store_path if state is not None else None,
                sdk_config=sdk_config,
                proxy=settings.proxy,
            ), policy)
            if resources is not None:
                resources.client = client
                client.restore_login(connection.user_id, connection.device_id,
                                     connection.access_token)
            yield client
        finally:
            primary = sys.exception()
            if resources is not None:
                cleanup = asyncio.create_task(resources.close())
            elif client is not None:
                cleanup = asyncio.create_task(client.close())
            else:
                cleanup = None
            if cleanup is not None:
                cancellation = await drain_matrix_task(cleanup)
                if primary is None or isinstance(primary, (asyncio.CancelledError,
                                                          MatrixSessionError)):
                    cleanup.result()
                    if cancellation is not None:
                        raise cancellation
