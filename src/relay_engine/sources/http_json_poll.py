import re
from collections.abc import Callable
from contextlib import AsyncExitStack
from sys import exception
from typing import Final

import httpx

from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.polling import SourceError
from relay_engine.sources.http_cleanup import drain, drain_primary
from relay_engine.sources.http_logging import owned_http_scope
from relay_engine.sources.http_mapping import cursor_text, decode_page, map_page
from relay_engine.sources.http_proxy import SocksProxyTransport

_PATH: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_CHUNK_BYTES: Final = 4096


class HttpJsonPollSource:
    def __init__(
        self, settings: HttpExecutionSettings, secrets: SecretProvider, *,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        _preflight(settings)
        if settings.proxy is not None and client_factory is not None:
            raise SourceError("request")
        self._settings = settings
        self._secrets = secrets
        self._client_factory = client_factory
        self._client: httpx.AsyncClient | None = None
        self._closed = False

    async def fetch(self, checkpoint: JsonValue) -> SourceBatch:
        with owned_http_scope():
            if self._closed:
                raise SourceError("request")
            params = list(self._settings.query_params)
            if self._settings.cursor_query_param is not None and checkpoint is not None:
                params.append((self._settings.cursor_query_param, cursor_text(checkpoint)))
            resources = AsyncExitStack()
            try:
                headers = list(self._settings.literal_headers)
                headers.extend((header, self._secrets.get(name))
                               for header, name in self._settings.secret_headers)
                if self._client is None:
                    self._client = self._new_client()
                response = await resources.enter_async_context(self._client.stream(
                    "GET", self._settings.url, headers=headers, params=tuple(params),
                    follow_redirects=False, timeout=self._timeout(),
                ))
                if not 200 <= response.status_code < 300:
                    raise SourceError("response")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=_CHUNK_BYTES):
                    if len(body) + len(chunk) > self._settings.max_decoded_response_bytes:
                        raise SourceError("limit")
                    body.extend(chunk)
                return map_page(decode_page(bytes(body)), self._settings)
            except (
                httpx.RequestError, httpx.InvalidURL, ConfigurationError, UnicodeError,
                ValueError, TimeoutError,
            ):
                raise SourceError("request") from None
            finally:
                primary = exception()
                try:
                    await drain_primary(
                        resources.aclose(), None if isinstance(primary, SourceError) else primary,
                    )
                except httpx.RequestError:
                    raise SourceError("request") from None

    def _timeout(self) -> httpx.Timeout:
        seconds = self._settings.timeout_seconds
        return httpx.Timeout(connect=seconds, read=seconds, write=seconds, pool=seconds)

    def _new_client(self) -> httpx.AsyncClient:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.AsyncClient(
            verify=True, trust_env=False, follow_redirects=False, timeout=self._timeout(),
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            transport=(None if self._settings.proxy is None
                       else SocksProxyTransport(self._settings.proxy)),
        )

    async def aclose(self) -> None:
        self._closed = True
        with owned_http_scope():
            if self._client is not None:
                try:
                    await drain(self._client.aclose())
                except httpx.RequestError:
                    raise SourceError("request") from None
                finally:
                    self._client = None


def _preflight(settings: HttpExecutionSettings) -> None:
    try:
        url = httpx.URL(settings.url)
    except httpx.InvalidURL:
        raise SourceError("request") from None
    if (url.scheme != "https" or not url.host or url.username or url.password
            or url.query or url.fragment):
        raise SourceError("request")
    for path in (settings.content_path, settings.items_path, settings.external_id_path,
                 settings.occurred_at_path, settings.next_checkpoint_path):
        if path is not None and _PATH.fullmatch(path) is None:
            raise SourceError("mapping")
    if settings.cursor_query_param is not None and any(
        name == settings.cursor_query_param for name, _ in settings.query_params
    ):
        raise SourceError("checkpoint")
