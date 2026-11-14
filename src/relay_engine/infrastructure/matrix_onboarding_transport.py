import asyncio
import ssl
from importlib.metadata import version
from math import isfinite
from types import TracebackType
from typing import Self, assert_never

from aiohttp import (
    ClientError,
    ClientResponse,
    ClientSession,
    ClientTimeout,
    DummyCookieJar,
    TCPConnector,
)
from aiohttp_socks import ProxyConnectionError, ProxyConnector, ProxyError, ProxyTimeoutError
from pydantic import JsonValue
from python_socks import ProxyType
from yarl import URL

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import AsyncClientConfig, ErrorResponse
from relay_engine.infrastructure.matrix_lifecycle import drain_matrix_task
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_onboarding_api import (
    AsyncClient,
    DiscoveryInfoResponse,
    LoginInfoResponse,
    LoginResponse,
)
from relay_engine.infrastructure.matrix_onboarding_auth import (
    MatrixOnboardingAuthConfig as MatrixOnboardingAuthConfig,
)
from relay_engine.infrastructure.matrix_onboarding_auth import MatrixOnboardingAuthPolicy
from relay_engine.infrastructure.matrix_onboarding_policy import MatrixOnboardingPolicy
from relay_engine.infrastructure.matrix_transport import (
    GuardedMatrixClient,
    MatrixTransportConfig,
    _single_attempt,
)


class MatrixOnboardingClient(GuardedMatrixClient, AsyncClient):
    policy: MatrixOnboardingPolicy

    def __init__(self, settings: MatrixTransportConfig, policy: MatrixOnboardingPolicy) -> None:
        super().__init__(settings, policy)


class MatrixOnboardingAuthClient(AsyncClient):
    def __init__(self, settings: MatrixOnboardingAuthConfig) -> None:
        if version("matrix-nio") != "0.26.0" or version("aiohttp") != "3.14.5":
            raise MatrixSessionError("permanent")
        self.settings = settings
        self._auth_policy = MatrixOnboardingAuthPolicy(settings)
        self._tls = settings.ssl_context or ssl.create_default_context()
        self._require_tls()
        self._closed = False
        self._closing: asyncio.Task[None] | None = None
        super().__init__(
            settings.homeserver, user=settings.user_id, store_path=None,
            config=AsyncClientConfig(
                encryption_enabled=False, max_timeouts=0, max_limit_exceeded=0,
                request_timeout=settings.timeout_seconds,
            ),
            ssl=self._tls, proxy=None,
        )

    def _require_tls(self) -> None:
        if not self._tls.check_hostname or self._tls.verify_mode != ssl.CERT_REQUIRED:
            raise MatrixSessionError("permanent")

    def confirm_homeserver(self, origin: str) -> None:
        """Record the caller's explicit origin confirmation; discovery alone grants no login."""
        if self._closed or self.access_token:
            raise MatrixSessionError("permanent")
        self._auth_policy.confirm_homeserver(origin)

    async def discovery_info(self) -> DiscoveryInfoResponse:
        with matrix_logging_scope():
            response = await super().discovery_info()
            match response:
                case DiscoveryInfoResponse():
                    return response
                case ErrorResponse():
                    raise MatrixSessionError("permanent")
                case unreachable:
                    assert_never(unreachable)

    async def login_info(self) -> LoginInfoResponse:
        with matrix_logging_scope():
            response = await super().login_info()
            match response:
                case LoginInfoResponse():
                    return response
                case ErrorResponse():
                    raise MatrixSessionError("permanent")
                case unreachable:
                    assert_never(unreachable)

    async def login(
        self, password: str | None = None, device_name: str | None = "", token: str | None = None,
    ) -> LoginResponse:
        with matrix_logging_scope():
            if password is None or token is not None:
                raise MatrixSessionError("permanent")
            response = await super().login(password, device_name, token)
            match response:
                case LoginResponse():
                    return response
                case ErrorResponse():
                    raise MatrixSessionError("permanent")
                case unreachable:
                    assert_never(unreachable)

    async def send(
        self, method: str, path: str, data: str | None = None,
        headers: dict[str, str] | None = None, trace_context: JsonValue = None,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> ClientResponse:
        if self._closed or (method == "POST" and self.access_token):
            raise MatrixSessionError("permanent")
        self._require_tls()
        origin = self._auth_policy.target(method, path, data)
        budget = self.settings.timeout_seconds
        if timeout is not None and isfinite(timeout) and timeout > 0:
            budget = min(budget, timeout)
        request_timeout = ClientTimeout(total=budget, connect=budget, sock_read=budget)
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
                connector=connector, timeout=request_timeout, trust_env=False,
                cookie_jar=DummyCookieJar(),
            )
        try:
            response = await self.client_session.request(
                method, URL(origin + path, encoded=True), data=data,
                headers={"Content-Type": "application/json"}, ssl=self._tls,
                proxy=None, allow_redirects=False, timeout=request_timeout,
                middlewares=(_single_attempt,),
            )
            completed = False
            try:
                await response.read()
                await GuardedMatrixClient._check_status(response)
                completed = True
                return response
            finally:
                if not completed:
                    response.close()
        except (ClientError, ProxyConnectionError, ProxyTimeoutError, ProxyError, OSError):
            raise MatrixSessionError("transient") from None

    async def _close_http(self) -> None:
        if self.client_session is not None:
            await self.client_session.close()
            self.client_session = None

    async def close(self) -> None:
        with matrix_logging_scope():
            self._closed = True
            if self._closing is None:
                self._closing = asyncio.create_task(self._close_http())
            cancellation = await drain_matrix_task(self._closing)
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
