import logging
from collections.abc import Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from sys import exception
from typing import Final

import httpx
from pydantic import ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import (
    PolymarketCheckpoint,
    PolymarketSettings,
    prepare_candidates,
)
from relay_engine.domain.polymarket_rendering import (
    PreparedObservation,
    PreparedPolymarketCandidates,
)
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.sources.http_cleanup import drain, drain_primary
from relay_engine.sources.http_logging import owned_http_scope
from relay_engine.sources.http_proxy import SocksProxyTransport
from relay_engine.sources.json_mapping import decode_page
from relay_engine.sources.polymarket_query import polymarket_events_query

_ENDPOINT: Final = "https://gamma-api.polymarket.com/events"
_LOGGER: Final = logging.getLogger(__name__)


class PolymarketTop10Source:
    def __init__(
        self, settings: PolymarketSettings, *, endpoint: str = _ENDPOINT,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        on_parse_fallback: Callable[[int], None] | None = None,
        exclude_tag_ids: frozenset[str] = frozenset(),
    ) -> None:
        if settings.proxy is not None and client_factory is not None:
            raise SourceError("request")
        try:
            url = httpx.URL(endpoint)
        except httpx.InvalidURL:
            raise SourceError("request") from None
        if (url.scheme != "https" or not url.host or url.username or url.password
                or url.query or url.fragment):
            raise SourceError("request")
        self._settings = settings
        self._endpoint = endpoint
        self._client_factory = client_factory
        self._on_parse_fallback = on_parse_fallback
        self._exclude_tag_ids = exclude_tag_ids
        self._query = polymarket_events_query((
            ("active", "true"), ("closed", "false"), ("archived", "false"),
            ("order", "volume24hr"), ("ascending", "false"),
            ("limit", str(settings.top_n)), ("offset", "0"),
        ), exclude_tag_ids=exclude_tag_ids)
        self._client: httpx.AsyncClient | None = None
        self._closed = False

    async def fetch(self, checkpoint: JsonValue) -> SourceBatch:
        return (await self.fetch_observation(checkpoint)).original_batch

    async def fetch_observation(self, checkpoint: JsonValue) -> PreparedObservation:
        candidates = await self.fetch_candidates(checkpoint)
        if candidates is None:
            return PreparedObservation(SourceBatch(events=()), None)
        return PreparedObservation(
            candidates.original_batch,
            candidates.render_plan if candidates.render_plan.parents else None,
        )

    async def fetch_candidates(
        self, checkpoint: JsonValue,
    ) -> PreparedPolymarketCandidates | None:
        if self._closed:
            raise SourceError("request")
        try:
            baseline = (
                None if checkpoint is None else PolymarketCheckpoint.model_validate(checkpoint)
            )
        except ValidationError:
            raise SourceError("checkpoint") from None
        with owned_http_scope():
            resources = AsyncExitStack()
            try:
                if self._client is None:
                    self._client = self._new_client()
                response = await resources.enter_async_context(self._client.stream(
                    "GET", self._endpoint, params=self._query,
                    follow_redirects=False, timeout=self._settings.timeout_seconds,
                ))
                if not 200 <= response.status_code < 300:
                    raise SourceError("response")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    if len(body) + len(chunk) > self._settings.max_decoded_response_bytes:
                        raise SourceError("limit")
                    body.extend(chunk)
                try:
                    document = decode_page(bytes(body))
                    acquired_at = datetime.now(UTC)
                    prepared = prepare_page(
                        document, now=acquired_at, exclude_tag_ids=self._exclude_tag_ids,
                        top_n=self._settings.top_n,
                    )
                except ValidationError:
                    raise SourceError("mapping") from None
            except (httpx.RequestError, httpx.InvalidURL, TimeoutError):
                raise SourceError("request") from None
            finally:
                primary = exception()
                try:
                    await drain_primary(
                        resources.aclose(), None if isinstance(primary, SourceError) else primary,
                    )
                except httpx.RequestError:
                    raise SourceError("request") from None
        for ordinal in prepared.parse_fallbacks:
            if self._on_parse_fallback is None:
                _LOGGER.error("optional_details_invalid parent_ordinal=%d", ordinal)
            else:
                try:
                    self._on_parse_fallback(ordinal)
                except SourceError:
                    raise ValueConstraintError(
                        "Polymarket parse fallback callback failed",
                    ) from None
        return prepare_candidates(
            prepared, baseline, self._settings.max_event_bytes, debug=self._settings.debug,
            tag_filter_enabled=bool(self._exclude_tag_ids),
            top_n=self._settings.top_n,
            max_text_bytes=self._settings.total_text_budget,
        )

    def _new_client(self) -> httpx.AsyncClient:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.AsyncClient(
            verify=True, trust_env=False, follow_redirects=False,
            timeout=self._settings.timeout_seconds,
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
