import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from types import TracebackType
from typing import Final

from relay_engine.domain.errors import ValueConstraintError

_SDK_WORKER: Final = ContextVar("relay_sdk_worker", default=False)
_OWNER: Final = threading.Lock()
_TRANSPORT_LOGGERS: Final = (
    "requests", "urllib3", "urllib3.connectionpool", "urllib3.connection",
    "urllib3.poolmanager", "urllib3.util.retry", "urllib3.response",
    "urllib3.http2.connection",
    "urllib3.contrib.pyopenssl", "urllib3.contrib.emscripten.response",
    "requests_oauthlib", "requests_oauthlib.oauth1_auth",
    "requests_oauthlib.oauth1_session", "requests_oauthlib.oauth2_session", "oauthlib",
    "oauthlib.oauth1.rfc5849", "oauthlib.oauth1.rfc5849.signature",
    "oauthlib.oauth1.rfc5849.endpoints.access_token",
    "oauthlib.oauth1.rfc5849.endpoints.request_token",
    "oauthlib.oauth1.rfc5849.endpoints.resource",
    "oauthlib.oauth1.rfc5849.endpoints.signature_only",
    "oauthlib.oauth2.rfc8628", "oauthlib.oauth2.rfc8628.endpoints.device_authorization",
    "oauthlib.oauth2.rfc8628.grant_types.device_code", "oauthlib.oauth2.rfc6749",
    "oauthlib.oauth2.rfc6749.request_validator",
    "oauthlib.oauth2.rfc6749.endpoints.authorization",
    "oauthlib.oauth2.rfc6749.endpoints.base", "oauthlib.oauth2.rfc6749.endpoints.introspect",
    "oauthlib.oauth2.rfc6749.endpoints.metadata", "oauthlib.oauth2.rfc6749.endpoints.resource",
    "oauthlib.oauth2.rfc6749.endpoints.revocation", "oauthlib.oauth2.rfc6749.endpoints.token",
    "oauthlib.oauth2.rfc6749.grant_types.authorization_code",
    "oauthlib.oauth2.rfc6749.grant_types.base",
    "oauthlib.oauth2.rfc6749.grant_types.client_credentials",
    "oauthlib.oauth2.rfc6749.grant_types.implicit",
    "oauthlib.oauth2.rfc6749.grant_types.refresh_token",
    "oauthlib.oauth2.rfc6749.grant_types.resource_owner_password_credentials",
    "oauthlib.openid.connect.core.request_validator",
    "oauthlib.openid.connect.core.endpoints.userinfo",
    "oauthlib.openid.connect.core.grant_types.authorization_code",
    "oauthlib.openid.connect.core.grant_types.base",
    "oauthlib.openid.connect.core.grant_types.dispatchers",
    "oauthlib.openid.connect.core.grant_types.hybrid",
    "oauthlib.openid.connect.core.grant_types.implicit",
    "oauthlib.openid.connect.core.grant_types.refresh_token",
)


@contextmanager
def sdk_worker_scope() -> Iterator[None]:
    token = _SDK_WORKER.set(True)
    try:
        yield
    finally:
        _SDK_WORKER.reset(token)


class _RejectSdk(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return False


class _RejectSdkTransport(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _SDK_WORKER.get()


class SdkLoggingGuard:
    def __init__(self) -> None:
        self._installed: list[tuple[logging.Logger, logging.Filter]] = []

    def __enter__(self) -> "SdkLoggingGuard":
        if not _OWNER.acquire(blocking=False):
            raise ValueConstraintError("SDK logging guard already has an owner")
        sdk = logging.getLogger("apprise")
        reject = _RejectSdk()
        sdk.addFilter(reject)
        self._installed.append((sdk, reject))
        transport_filter = _RejectSdkTransport()
        for name in _TRANSPORT_LOGGERS:
            transport = logging.getLogger(name)
            transport.addFilter(transport_filter)
            self._installed.append((transport, transport_filter))
        return self

    def close(self) -> None:
        if self._installed:
            for logger, installed_filter in self._installed:
                logger.removeFilter(installed_filter)
            self._installed.clear()
            _OWNER.release()

    def __exit__(
        self, exception_type: type[BaseException] | None,
        exception: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        self.close()
