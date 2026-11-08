import asyncio
import logging
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.http11 import Request, Response

from tests.sources.tls_fixture import tls_certificate

type RequestHook = Callable[
    [ServerConnection, Request], Awaitable[Response | None] | Response | None,
]


@dataclass(frozen=True, slots=True)
class WssServer:
    server: Server
    url: str
    ssl_context: ssl.SSLContext
    certificate_path: Path
    release: asyncio.Event = field(default_factory=asyncio.Event)


@asynccontextmanager
async def wss_server(
    handler: Callable[[ServerConnection], Awaitable[None]], *,
    process_request: RequestHook | None = None,
    create_connection: type[ServerConnection] | None = None,
) -> AsyncIterator[WssServer]:
    """Serve verified loopback WSS with public SDK hooks and no application message buffer.

    Handlers should await recv(), wait_closed(), or the yielded release gate.
    Teardown opens that gate before closing connections and draining handlers.
    Independent handler gates remain caller-owned and must be released by the caller.
    """
    logger = logging.Logger("relay.tests.wss-server")
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    with tls_certificate(prefix="relay-wss-") as tls:
        async with serve(
            handler, "127.0.0.1", 0, ssl=tls.server_context, logger=logger,
            process_request=process_request, create_connection=create_connection,
            open_timeout=2, close_timeout=2, ping_interval=None,
            compression=None, max_queue=4,
        ) as server:
            fixture = WssServer(
                server=server, url=f"wss://127.0.0.1:{server.sockets[0].getsockname()[1]}",
                ssl_context=tls.client_context, certificate_path=tls.certificate_path,
            )
            try:
                yield fixture
            finally:
                fixture.release.set()
