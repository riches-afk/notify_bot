import asyncio
import ssl
import sys
from collections.abc import Callable
from dataclasses import replace
from typing import assert_never

from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK

from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.polling import SourceError
from relay_engine.domain.streaming import FrameRejectionReason, StreamPolicy
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.ws_connection import WsConnection, preflight, settle
from relay_engine.sources.ws_mapping import map_message


class WsJsonSource:
    """One explicit WSS attempt; SDK message-size violations terminate rather than skip frames."""

    def __init__(
        self, settings: WebSocketExecutionSettings, secrets: SecretProvider, *,
        on_rejected: Callable[[FrameRejectionReason], None],
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._settings = replace(settings)
        self._subscription = preflight(self._settings, ssl_context)
        self._secrets = secrets
        self._on_rejected = on_rejected
        self._context = ssl_context
        self._active: WsIterator | None = None
        self._closed = False

    @property
    def streaming_policy(self) -> StreamPolicy:
        return StreamPolicy("none", self._settings.reconnect_max_seconds)

    def stream(self, checkpoint: JsonValue) -> "WsIterator":
        if self._closed:
            raise SourceError("request")
        if self._active is not None:
            raise ValueConstraintError("WebSocket stream cannot overlap")
        self._active = WsIterator(self)
        return self._active

    async def aclose(self) -> None:
        self._closed = True
        if self._active is not None:
            await self._active.aclose()


class WsIterator:
    def __init__(self, source: WsJsonSource) -> None:
        self._source = source
        self._connection = WsConnection(source._settings, source._secrets, source._context)
        self._pending: asyncio.Task[SourceBatch] | None = None
        self._closing: asyncio.Task[None] | None = None
        self._advancing = False

    def __aiter__(self) -> "WsIterator":
        return self

    async def __anext__(self) -> SourceBatch:
        if self._closing is not None:
            raise StopAsyncIteration
        if self._advancing:
            raise ValueConstraintError("WebSocket receive cannot overlap")
        self._advancing = True
        task = asyncio.create_task(self._receive())
        self._pending = task
        completed = False
        try:
            result = await asyncio.shield(task)
            completed = True
            return result
        finally:
            primary = None if completed else sys.exception()
            if not completed:
                if not task.done():
                    task.cancel()
                closing = self._close_task()
                cancellation = await settle(closing)
                if primary is not None and not isinstance(primary, StopAsyncIteration):
                    raise primary
                if cancellation is not None:
                    raise cancellation
                closing.result()
            self._pending = None
            self._advancing = False

    async def _receive(self) -> SourceBatch:
        connection = self._connection.connection
        if connection is None:
            connection = await self._connection.open(self._source._subscription)
        while True:
            try:
                message = await connection.recv()
            except ConnectionClosedOK:
                raise StopAsyncIteration from None
            except (ConnectionClosedError, OSError, TimeoutError):
                raise SourceError("request") from None
            try:
                return map_message(message, self._source._settings)
            except SourceError as rejection:
                match rejection.code:
                    case "decode" | "mapping" | "limit" as reason:
                        try:
                            self._source._on_rejected(reason)
                        except SourceError:
                            raise ValueConstraintError(
                                "WebSocket rejection callback failed",
                            ) from None
                    case "request" | "response" | "checkpoint":
                        raise
                    case unreachable:
                        assert_never(unreachable)

    def _close_task(self) -> asyncio.Task[None]:
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        return self._closing

    async def aclose(self) -> None:
        closing = self._close_task()
        cancellation = await settle(closing)
        if cancellation is not None:
            raise cancellation
        closing.result()

    async def _close(self) -> None:
        try:
            if self._pending is not None:
                if not self._pending.done():
                    self._pending.cancel()
                await settle(self._pending)
            await self._connection.aclose()
        finally:
            if self._source._active is self:
                self._source._active = None
