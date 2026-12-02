import asyncio
from hashlib import sha256
from typing import assert_never

from relay_engine.clients.matrix_preparation import prepare_connection, prepare_room
from relay_engine.clients.matrix_presentation import render_matrix_html
from relay_engine.contracts.matrix_session import MatrixSession, MatrixSessionFactory
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.client_options import ClientExecutionPolicy
from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.matrix import MatrixConnection, MatrixMessage, MatrixReceipt
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.models import (
    ClientCapabilities,
    DeliveryRequest,
    JsonContent,
    JsonValue,
    SendResult,
    TextContent,
)


class MatrixClient:
    def __init__(
        self, options: MatrixOptions, secrets: SecretProvider,
        session_factory: MatrixSessionFactory,
    ) -> None:
        self._options = options
        self._secrets = secrets
        self._session_factory = session_factory
        self._connection: MatrixConnection | None = None
        self._session: MatrixSession | None = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._closing: asyncio.Task[None] | None = None

    @property
    def capabilities(self) -> ClientCapabilities:
        return ClientCapabilities(content_kinds=frozenset({"text"}), supports_reply=False)

    @property
    def execution_policy(self) -> ClientExecutionPolicy:
        return ClientExecutionPolicy(self._options.timeout_seconds, self._options.max_concurrency)

    async def validate_destination(self, destination: dict[str, JsonValue]) -> None:
        self._prepare(destination)

    async def send(self, request: DeliveryRequest) -> SendResult:
        self._ensure_open()
        match request.content:
            case TextContent(text=body, presentation=presentation):
                if not body:
                    raise SendError("permanent", code="send_permanent")
                formatted_body = None if presentation is None else render_matrix_html(presentation)
            case JsonContent():
                raise SendError("permanent", code="client_incompatible")
            case unreachable:
                assert_never(unreachable)
        async with self._lock:
            connection, room = self._prepare(request.destination)
            transaction = "relay-" + sha256(request.delivery_id.encode("utf-8")).hexdigest()
            message = MatrixMessage(room, body, transaction, formatted_body=formatted_body)
            sending = asyncio.create_task(self._send_encrypted(message, connection))
            settled = asyncio.gather(sending, return_exceptions=True)
            try:
                await asyncio.shield(settled)
            except asyncio.CancelledError as cancellation:
                failure = (
                    sending.exception() if sending.done() and not sending.cancelled() else None
                )
                sending.cancel()
                await _drain(settled)
                if failure is not None and not isinstance(failure, SendError):
                    raise failure from None
                raise cancellation
            receipt = sending.result()
            return SendResult(remote_message_id=receipt.event_id)

    async def aclose(self) -> None:
        self._closed = True
        if self._closing is None:
            self._closing = asyncio.create_task(self._close_session())
        settled = asyncio.gather(self._closing, return_exceptions=True)
        cancellation = await _drain(settled)
        self._closing.result()
        if cancellation is not None:
            raise cancellation

    def _ensure_open(self) -> None:
        if self._closed:
            raise ValueConstraintError("Matrix client is closed")

    def _prepare(
        self, destination: dict[str, JsonValue],
    ) -> tuple[MatrixConnection, str]:
        self._ensure_open()
        room = prepare_room(destination, self._secrets)
        connection = prepare_connection(self._options, self._secrets)
        if self._connection is not None and self._connection != connection:
            raise SendError("permanent", code="client_incompatible")
        if self._connection is None:
            self._connection = connection
        return self._connection, room

    async def _send_encrypted(
        self, message: MatrixMessage, connection: MatrixConnection,
    ) -> MatrixReceipt:
        try:
            if self._session is None:
                self._session = self._session_factory(self._options, connection)
            return await self._session.send_encrypted(message)
        except MatrixSessionError as error:
            raise SendError(error.category, error.retry_after_seconds) from None

    async def _close_session(self) -> None:
        async with self._lock:
            if self._session is not None:
                try:
                    await self._session.aclose()
                except MatrixSessionError as error:
                    raise SendError(error.category, error.retry_after_seconds) from None


async def _drain[Result](settled: asyncio.Future[Result]) -> asyncio.CancelledError | None:
    cancellation = None
    while not settled.done():
        try:
            await asyncio.shield(settled)
        except asyncio.CancelledError as interrupted:
            if cancellation is None:
                cancellation = interrupted
    settled.result()
    return cancellation
