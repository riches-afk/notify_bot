import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from unittest.mock import patch

from websockets.asyncio.client import ClientConnection

from relay_engine.domain.streaming import FrameRejectionReason
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.sources.ws_fixture import WssServer


def source_for(
    server: WssServer, settings: WebSocketExecutionSettings | None = None,
    rejected: list[FrameRejectionReason] | None = None,
) -> WsJsonSource:
    return WsJsonSource(
        replace(settings, url=server.url) if settings is not None else
        WebSocketExecutionSettings(server.url, "payload", "json"),
        RecordingSecrets(), on_rejected=([] if rejected is None else rejected).append,
        ssl_context=server.ssl_context,
    )


async def turn() -> None:
    loop = asyncio.get_running_loop()
    ready = loop.create_future()
    loop.call_soon(ready.set_result, None)
    await ready


@dataclass(frozen=True, slots=True)
class SubscriptionStall:
    entered: asyncio.Event = field(default_factory=asyncio.Event)


@contextmanager
def stalled_subscription() -> Iterator[SubscriptionStall]:
    gate = SubscriptionStall()
    send = ClientConnection.send
    timers: list[asyncio.TimerHandle] = []

    async def stalled_send(connection: ClientConnection, message: str) -> None:
        connection.pause_writing()
        timers.append(asyncio.get_running_loop().call_later(0.5, connection.resume_writing))
        gate.entered.set()
        await send(connection, message)

    try:
        with patch.object(ClientConnection, "send", stalled_send):
            yield gate
    finally:
        for timer in timers:
            timer.cancel()
