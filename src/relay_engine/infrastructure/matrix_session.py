import asyncio
import ssl
import sys
from pathlib import Path

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix import MatrixConnection, MatrixMessage, MatrixReceipt
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.matrix_api import AsyncClientConfig
from relay_engine.infrastructure.matrix_lifecycle import MatrixResources, drain_matrix_task
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_preparation import prepare_matrix_room
from relay_engine.infrastructure.matrix_sending import (
    MatrixSendProgress,
    send_matrix_message,
    share_matrix_room,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient, MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy


class NioMatrixSession:
    """Inert handle; each serial attempt owns fresh SDK state until HTTP/SQL physically close."""

    def __init__(
        self, options: MatrixOptions, connection: MatrixConnection, *,
        ssl_context: ssl.SSLContext | None = None,
        proxy: Socks5Proxy | None = None,
        required_room: str | None = None,
    ) -> None:
        self._options = options
        self._connection = connection
        self._ssl_context = ssl_context
        self._proxy = proxy
        self._required_room = required_room
        self._active: asyncio.Task[MatrixReceipt] | None = None
        self._closed = False
        self._closing: asyncio.Task[None] | None = None
        self._resources: MatrixResources | None = None

    async def send_encrypted(self, message: MatrixMessage) -> MatrixReceipt:
        if self._closed or self._active is not None or self._resources is not None:
            raise ValueConstraintError("Matrix session is closed or busy")
        if self._required_room is not None and message.room_id != self._required_room:
            raise MatrixSessionError("permanent")
        operation = asyncio.create_task(self._attempt(message))
        self._active = operation
        collector = asyncio.gather(operation, return_exceptions=True)
        cancellation = None
        try:
            try:
                await asyncio.shield(collector)
            except asyncio.CancelledError as interrupted:
                cancellation = interrupted
                operation.cancel()
                await drain_matrix_task(operation)
            if not operation.cancelled():
                result = operation.result()
                if cancellation is not None:
                    raise cancellation
                return result
            assert cancellation is not None
            raise cancellation
        finally:
            self._active = None

    async def _attempt(self, message: MatrixMessage) -> MatrixReceipt:
        with matrix_logging_scope():
            state = open_matrix_state(self._connection, Path(self._options.crypto_store_path))
            resources = MatrixResources(state)
            self._resources = resources
            try:
                async def save_account() -> None:
                    attached = resources.client
                    assert attached is not None and attached.olm is not None
                    state.attach_store().save_account(attached.olm.account)

                policy = MatrixTransportPolicy(message.room_id, save_account=save_account)
                client = GuardedMatrixClient(MatrixTransportConfig(
                    self._connection, self._options.timeout_seconds, self._ssl_context,
                    self._options.crypto_store_path, AsyncClientConfig(
                        store=state.store_factory, store_name="crypto.db",
                        pickle_key=self._connection.pickle_key, encryption_enabled=True,
                        store_sync_tokens=True,
                    ),
                    proxy=self._proxy,
                ), policy)
                resources.client = client
                client.restore_login(self._connection.user_id, self._connection.device_id,
                                     self._connection.access_token)
                progress = MatrixSendProgress()
                deadline = asyncio.timeout(self._options.timeout_seconds)
                try:
                    async with deadline:
                        with policy.attempt():
                            prepared = await prepare_matrix_room(
                                client, state, self._connection,
                                required=self._required_room is not None,
                            )
                            await share_matrix_room(client, prepared)
                            return await send_matrix_message(client, message, progress)
                except TimeoutError:
                    if not deadline.expired():
                        raise
                    raise MatrixSessionError(
                        "unknown" if progress.room_entered else "transient",
                    ) from None
            finally:
                primary = sys.exception()
                attached = resources.client
                if attached is not None and attached.olm is not None:
                    attached.olm.outbound_group_sessions.clear()
                cleanup = asyncio.create_task(resources.close())
                cancellation = await drain_matrix_task(cleanup)
                if resources.closed:
                    self._resources = None
                if primary is None or isinstance(primary, (asyncio.CancelledError,
                                                          MatrixSessionError)):
                    cleanup.result()
                    if cancellation is not None:
                        raise cancellation

    async def aclose(self) -> None:
        self._closed = True
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        cancellation = await drain_matrix_task(self._closing)
        self._closing.result()
        if cancellation is not None:
            raise cancellation

    async def _close(self) -> None:
        active = self._active
        primary = None
        if active is not None:
            await drain_matrix_task(active)
            if not active.cancelled():
                error = active.exception()
                if error is not None and not isinstance(error, MatrixSessionError):
                    primary = error
        resources = self._resources
        if resources is not None:
            cleanup = asyncio.create_task(resources.close())
            await drain_matrix_task(cleanup)
            if resources.closed:
                self._resources = None
            if primary is None:
                cleanup.result()
        if primary is not None:
            raise primary
