import asyncio
import json
import logging
import re
import ssl
import sys
from typing import TypedDict
from urllib.parse import quote, urljoin, urlsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.datastructures import HeadersLike
from websockets.exceptions import (
    ConnectionClosed,
    ConnectionClosedError,
    InvalidHandshake,
    InvalidProxy,
    InvalidStatus,
    InvalidURI,
    ProxyError,
)
from websockets.headers import validate_subprotocols
from websockets.http11 import USER_AGENT
from websockets.typing import Subprotocol
from websockets.uri import parse_uri

from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polling import SourceError
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.sources.json_mapping import decode_page


class _DirectEndpoint(TypedDict, total=False):
    host: str
    port: int


def _socks5h_url(proxy: Socks5Proxy) -> str:
    host = f"[{proxy.host}]" if ":" in proxy.host else proxy.host
    auth = ""
    if proxy.auth is not None:
        username, password = proxy.auth
        auth = f"{quote(username, safe='')}:{quote(password, safe='')}@"
    return f"socks5h://{auth}{host}:{proxy.port}"


def _check_redirect(original_url: str, location: str) -> None:
    try:
        original = parse_uri(original_url)
        destination = urljoin(original_url, location)
        redirect = parse_uri(destination)
        if (redirect.user_info is not None or urlsplit(destination).port == 0
                or "${" in location or any(character.isspace() for character in location)
                or (redirect.secure, redirect.host, redirect.port)
                != (original.secure, original.host, original.port)):
            raise SourceError("response") from None
    except (InvalidURI, ValueError):
        raise SourceError("response") from None


def preflight(settings: WebSocketExecutionSettings, context: ssl.SSLContext | None) -> str | None:
    try:
        uri = parse_uri(settings.url)
        port = urlsplit(settings.url).port
        if (not uri.secure or uri.user_info is not None or uri.query
                or port == 0 or "${" in settings.url
                or any(character.isspace() for character in settings.url)):
            raise SourceError("response")
        validate_subprotocols(tuple(Subprotocol(value) for value in settings.subprotocols))
        if context is not None and (
            context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname
        ):
            raise SourceError("response")
    except (InvalidURI, ValueError):
        raise SourceError("response") from None
    for path in (settings.content_path, settings.external_id_path):
        if path is not None and re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*", path,
        ) is None:
            raise SourceError("mapping")
    if settings.subscription_json is None:
        return None
    try:
        subscription = json.dumps(settings.subscription_json, ensure_ascii=False,
                                  sort_keys=True, separators=(",", ":"), allow_nan=False)
        decode_page(subscription.encode("utf-8"))
    except (ValueError, UnicodeError, RecursionError, SourceError):
        raise SourceError("response") from None
    return subscription


async def settle[Result](task: asyncio.Task[Result]) -> asyncio.CancelledError | None:
    settled = asyncio.gather(task, return_exceptions=True)
    cancellation = None
    while not settled.done():
        try:
            await asyncio.shield(settled)
        except asyncio.CancelledError as interrupted:
            if cancellation is None:
                cancellation = interrupted
    settled.result()
    return cancellation


class WsConnection:
    def __init__(self, settings: WebSocketExecutionSettings, secrets: SecretProvider,
                 context: ssl.SSLContext | None) -> None:
        self._settings = settings
        self._secrets = secrets
        self._context = context
        self._transports: list[tuple[ClientConnection, asyncio.BaseTransport]] = []
        self.connection: ClientConnection | None = None

    async def open(self, subscription: str | None) -> ClientConnection:
        settings = self._settings
        try:
            headers = list(settings.literal_headers)
            headers.extend((header, self._secrets.get(name))
                           for header, name in settings.secret_headers)
        except ConfigurationError:
            raise SourceError("request") from None
        logger = logging.Logger("relay.ws.owned")
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        transports = self._transports

        class OwnedConnection(ClientConnection):
            def connection_made(self, transport: asyncio.BaseTransport) -> None:
                super().connection_made(transport)
                transports.append((self, transport))

            async def handshake(
                self, additional_headers: HeadersLike | None = None,
                user_agent_header: str | None = USER_AGENT,
            ) -> None:
                try:
                    await super().handshake(additional_headers, user_agent_header)
                except InvalidStatus as failure:
                    if (failure.response.status_code in (300, 301, 302, 303, 307, 308)
                            and "Location" in failure.response.headers):
                        locations = failure.response.headers.get_all("Location")
                        if len(locations) != 1:
                            raise SourceError("response") from None
                        _check_redirect(settings.url, locations[0])
                    raise

        try:
            uri = parse_uri(settings.url)
            endpoint: _DirectEndpoint = {}
            if settings.proxy is None:
                endpoint = {"host": uri.host, "port": uri.port}
            self.connection = await connect(
                settings.url, ssl=self._context if self._context is not None else True,
                proxy=None if settings.proxy is None else _socks5h_url(settings.proxy),
                additional_headers=headers,
                subprotocols=(tuple(Subprotocol(value) for value in settings.subprotocols)
                              if settings.subprotocols else None),
                compression=None, open_timeout=settings.connect_timeout_seconds,
                ping_interval=settings.heartbeat_seconds, ping_timeout=settings.heartbeat_seconds,
                close_timeout=settings.close_timeout_seconds, max_queue=1,
                max_size=settings.max_message_bytes, write_limit=32768,
                logger=logger, create_connection=OwnedConnection, **endpoint,
            )
        except (OSError, TimeoutError, ProxyError, InvalidProxy):
            raise SourceError("request") from None
        except (InvalidHandshake, InvalidURI, ValueError):
            raise SourceError("response") from None
        if subscription is not None:
            try:
                async with asyncio.timeout(settings.connect_timeout_seconds):
                    await self.connection.send(subscription)
            except (OSError, TimeoutError, ConnectionClosed):
                raise SourceError("request") from None
        return self.connection

    async def aclose(self) -> None:
        completed = False
        try:
            if self.connection is not None:
                try:
                    await self.connection.close()
                except (OSError, TimeoutError, ConnectionClosedError):
                    raise SourceError("request") from None
            completed = True
        finally:
            primary = None if completed else sys.exception()
            for _, transport in self._transports:
                if primary is not None:
                    transport.close()
            draining = [asyncio.create_task(_wait_closed(connection))
                        for connection, _ in self._transports]
            try:
                await asyncio.gather(*draining, return_exceptions=True)
                if primary is not None:
                    raise primary
                for task in draining:
                    task.result()
            finally:
                self._transports.clear()


async def _wait_closed(connection: ClientConnection) -> None:
    try:
        await connection.wait_closed()
    except (OSError, TimeoutError, ConnectionClosedError):
        raise SourceError("request") from None
