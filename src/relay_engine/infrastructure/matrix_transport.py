import asyncio
import ssl
from dataclasses import dataclass, field, replace
from importlib.metadata import version
from math import isfinite
from types import TracebackType
from typing import Self
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from aiohttp import (
    ClientError,
    ClientHandlerType,
    ClientRequest,
    ClientResponse,
    ClientSession,
    ClientTimeout,
    DummyCookieJar,
    TCPConnector,
)
from aiohttp_socks import ProxyConnectionError, ProxyConnector, ProxyError, ProxyTimeoutError
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError
from python_socks import ProxyType
from yarl import URL

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.matrix_api import AsyncClient, AsyncClientConfig
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy


class _MatrixRateLimitResponse(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    retry_after_ms: int = Field(ge=0)


@dataclass(frozen=True, slots=True)
class MatrixTransportConfig:
    connection: MatrixConnection = field(repr=False)
    timeout_seconds: float = 10
    ssl_context: ssl.SSLContext | None = field(default=None, repr=False)
    store_path: str | None = field(default=None, repr=False)
    sdk_config: AsyncClientConfig = field(default_factory=lambda: AsyncClientConfig(store=None),
                                         repr=False)
    proxy: Socks5Proxy | None = field(default=None, repr=False)


async def _single_attempt(request: ClientRequest, handler: ClientHandlerType) -> ClientResponse:
    """Translate before aiohttp's idempotent disconnect retry catches its own error types."""
    try:
        return await handler(request)
    except (ClientError, TimeoutError):
        raise MatrixSessionError("transient") from None


class GuardedMatrixClient(AsyncClient):
    def __init__(self, settings: MatrixTransportConfig, policy: MatrixTransportPolicy) -> None:
        if version("matrix-nio") != "0.26.0" or version("aiohttp") != "3.14.5":
            raise MatrixSessionError("permanent")
        if not isfinite(settings.timeout_seconds) or settings.timeout_seconds <= 0:
            raise MatrixSessionError("permanent")
        self.settings = settings
        self.policy = policy
        self._tls = settings.ssl_context or ssl.create_default_context()
        self._require_tls()
        self._closed = False
        self._closing: asyncio.Task[None] | None = None
        connection = settings.connection
        super().__init__(
            connection.homeserver, user=connection.user_id, device_id=connection.device_id,
            store_path=settings.store_path,
            config=replace(settings.sdk_config, max_timeouts=0, max_limit_exceeded=0,
                           request_timeout=settings.timeout_seconds),
            ssl=self._tls, proxy=None,
        )
        self.access_token = connection.access_token
        self.user_id = connection.user_id

    def _require_tls(self) -> None:
        if not self._tls.check_hostname or self._tls.verify_mode != ssl.CERT_REQUIRED:
            raise MatrixSessionError("permanent")

    async def send(
        self, method: str, path: str, data: str | None = None,
        headers: dict[str, str] | None = None, trace_context: JsonValue = None,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> ClientResponse:
        """Only public nio 0.26.0 send is overridden; buffered responses retain their raw JSON."""
        completed = False
        try:
            if self._closed:
                raise MatrixSessionError("permanent")
            self._require_tls()
            upload = self.policy.check(method, path, data)
            if upload:
                save = self.policy.save_account
                assert save is not None
                await save()
            budget = self.settings.timeout_seconds
            if timeout is not None and isfinite(timeout) and timeout > 0:
                budget = min(budget, timeout)
            request_timeout = ClientTimeout(total=budget, connect=budget, sock_read=budget)
            parsed = urlsplit(path)
            query = urlencode([(key, value) for key, value in parse_qsl(
                parsed.query, keep_blank_values=True,
            ) if key != "access_token"])
            safe_path = urlunsplit(("", "", parsed.path, query, ""))
            connection = self.settings.connection
            url = URL(connection.homeserver.rstrip("/") + safe_path, encoded=True)
            if self.client_session is None:
                proxy = self.settings.proxy
                if proxy is None:
                    connector = TCPConnector(ssl=self._tls, limit=1)
                else:
                    connector = ProxyConnector(
                        host=proxy.host, port=proxy.port, proxy_type=ProxyType.SOCKS5,
                        username=proxy.auth[0] if proxy.auth else None,
                        password=proxy.auth[1] if proxy.auth else None,
                        rdns=True, ssl=self._tls, limit=1,
                    )
                self.client_session = ClientSession(
                    connector=connector,
                    timeout=request_timeout, trust_env=False, cookie_jar=DummyCookieJar(),
                )
            try:
                response = await self.client_session.request(
                    method, url, data=data, headers={
                        "Authorization": f"Bearer {connection.access_token}",
                        "Content-Type": "application/json",
                    }, ssl=self._tls, proxy=None, allow_redirects=False,
                    timeout=request_timeout, middlewares=(_single_attempt,),
                )
                try:
                    await response.read()
                    await self._check_status(response)
                    completed = True
                    return response
                finally:
                    if not completed:
                        response.close()
            except (ClientError, ProxyConnectionError, ProxyTimeoutError, ProxyError, OSError):
                raise MatrixSessionError("transient") from None
        finally:
            if not completed:
                self.policy.disarm()

    @staticmethod
    async def _check_status(response: ClientResponse) -> None:
        if response.status == 429:
            retry_after = None
            value = response.headers.get("Retry-After", "")
            try:
                seconds = float(value)
            except ValueError:
                seconds = -1
            if isfinite(seconds) and seconds >= 0:
                retry_after = seconds
            else:
                try:
                    hint = _MatrixRateLimitResponse.model_validate_json(await response.read())
                    retry_after = hint.retry_after_ms / 1000
                except (ValidationError, OverflowError):
                    retry_after = None
            raise MatrixSessionError("rate_limited", retry_after)
        if response.status >= 500:
            raise MatrixSessionError("transient")
        if not 200 <= response.status < 300:
            raise MatrixSessionError("permanent")

    async def _close_http(self) -> None:
        if self.client_session is not None:
            await self.client_session.close()
            self.client_session = None

    async def close(self) -> None:
        """Drain physical aiohttp close through repeated cancellation before propagating it."""
        self._closed = True
        self.policy.disarm()
        if self._closing is None:
            self._closing = asyncio.create_task(self._close_http())
        collector = asyncio.gather(self._closing, return_exceptions=True)
        cancellation: asyncio.CancelledError | None = None
        while not collector.done():
            try:
                await asyncio.shield(collector)
            except asyncio.CancelledError as interrupted:
                if cancellation is None:
                    cancellation = interrupted
        self._closing.result()
        if cancellation is not None:
            raise cancellation

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exception_type: type[BaseException] | None, exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()
