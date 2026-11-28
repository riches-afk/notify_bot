from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from relay_engine.application.network_runtime import preflight_network
from relay_engine.application.polling_tasks import collect
from relay_engine.application.polymarket_factory import (
    PolymarketTop10Factory,
    report_parse_fallback,
)
from relay_engine.application.polymarket_llm_runtime import bind_polymarket_acquire
from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.application.source_registry import source_registry
from relay_engine.application.source_runtime import OwnedPollingSource, _Closeable, _dedup
from relay_engine.application.websocket_factory import WsJsonFactory
from relay_engine.contracts.plugins import PluginAdapter, SourcePluginCapabilities
from relay_engine.contracts.polling import PollingReporter
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.source import PollingSource, StreamingSource
from relay_engine.contracts.streaming import StreamingPolicyProvider, StreamReport, StreamReporter
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.models import MAX_EVENT_BYTES
from relay_engine.domain.polling import PollBinding
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.streaming import FrameRejectionReason, StreamBinding, StreamPolicy
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.config_schema import SourceConfig
from relay_engine.infrastructure.plugin_schemas import (
    HttpOptions,
    PolymarketTop10Options,
    WebSocketOptions,
)
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.source_credentials import is_secret_header
from relay_engine.infrastructure.source_options_validation import _validate_source_options
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source

if TYPE_CHECKING:
    from relay_engine.contracts.llm import LlmService


@dataclass(frozen=True, slots=True)
class OwnedStreamingSource:
    source: StreamingSource
    binding: StreamBinding


@dataclass(frozen=True, slots=True)
class StreamingSources:
    polling: tuple[OwnedPollingSource, ...]
    streaming: tuple[OwnedStreamingSource, ...]


@dataclass(frozen=True, slots=True)
class _PreparedSource:
    config: SourceConfig
    create: Callable[[], PluginAdapter]
    polymarket_options: PolymarketTop10Options | None


@asynccontextmanager
async def open_streaming_source_runtime(
    parsed: ParsedConfiguration, *, secrets: SecretProvider, reporter: StreamReporter,
    registry: Registry | None = None, max_decoded_response_bytes: int = 33_554_432,
    max_message_bytes: int = 1_048_576,
    max_event_bytes: int = MAX_EVENT_BYTES,
    polling_reporter: PollingReporter | None = None,
    llm_service: LlmService | None = None,
) -> AsyncIterator[StreamingSources]:
    proxy = preflight_network(parsed.config, secrets=secrets, registry=registry)
    for value, maximum in ((max_decoded_response_bytes, 33_554_432),
                           (max_message_bytes, 1_048_576), (max_event_bytes, MAX_EVENT_BYTES)):
        if type(value) is not int or not 0 < value <= maximum:
            raise ValueConstraintError("source byte limit must be a positive supported integer")
    event_limit = min(max_event_bytes, parsed.config.engine.max_event_bytes)
    selected = source_registry() if registry is None else registry
    prepared = []
    for index, source in enumerate(parsed.config.sources):
        if not source.enabled:
            continue
        try:
            plugin = selected.get("sources", source.plugin)
        except ConfigurationError:
            raise ConfigurationError("sources.plugin", "source plugin is unavailable") from None
        try:
            options = plugin.options_schema.model_validate(deepcopy(source.options))
        except ValueError:
            raise ConfigurationError("sources.options", "invalid source options") from None
        _validate_source_options(source, options, index)
        match options:
            case HttpOptions() | WebSocketOptions():
                _require_secrets(options, secrets)
        create: Callable[[], PluginAdapter]
        polymarket_options: PolymarketTop10Options | None = None
        match source.plugin, options:
            case "http_json_poll", HttpOptions() if registry is None:
                http_factory = HttpJsonPollFactory(
                    secrets, timeout_seconds=source.timeout_seconds,
                    max_event_bytes=event_limit,
                    max_batch_events=parsed.config.engine.max_batch_events,
                    max_decoded_response_bytes=max_decoded_response_bytes,
                    proxy=proxy,
                )
                http_factory.execution_settings(options)
                create = partial(http_factory.create, options)
            case "polymarket_top10", PolymarketTop10Options() if registry is None:
                polymarket_options = options
                polymarket_factory = PolymarketTop10Factory(PolymarketSettings(
                    timeout_seconds=source.timeout_seconds,
                    max_event_bytes=event_limit,
                    max_decoded_response_bytes=max_decoded_response_bytes,
                    proxy=proxy,
                ), on_parse_fallback=(None if polling_reporter is None else partial(
                    report_parse_fallback, polling_reporter, source.id,
                )))
                create = partial(polymarket_factory.create, options)
            case "ws_json", WebSocketOptions() if registry is None:
                ws_factory = WsJsonFactory(
                    secrets=secrets, on_rejected=partial(_rejected, reporter, source.id),
                    max_event_bytes=event_limit,
                    max_message_bytes=max_message_bytes,
                    proxy=proxy,
                )
                ws_factory.execution_settings(options)
                create = partial(ws_factory.create, options)
            case _:
                if (plugin.schema_only or plugin.factory is None or plugin.api_version != 1
                        or not isinstance(plugin.capabilities, SourcePluginCapabilities)):
                    raise ConfigurationError("sources.plugin", "source plugin is not executable")
                create = partial(plugin.factory, options)
        prepared.append(_PreparedSource(source, create, polymarket_options))
    resources = AsyncExitStack()
    completed = False
    try:
        polling: list[OwnedPollingSource] = []
        streaming: list[OwnedStreamingSource] = []
        for item in prepared:
            adapter = item.create()
            if isinstance(adapter, _Closeable):
                resources.push_async_callback(adapter.aclose)
            if isinstance(adapter, PollingSource) and isinstance(adapter, StreamingSource):
                raise ConfigurationError("sources", "source must implement exactly one mode")
            source = item.config
            dedup = _dedup(source)
            match adapter:
                case StreamingSource():
                    policy = StreamPolicy("none", 60)
                    if isinstance(adapter, StreamingPolicyProvider):
                        policy = adapter.streaming_policy
                    streaming.append(OwnedStreamingSource(adapter, StreamBinding(
                        source.id, parsed.snapshot.config_hash, dedup, policy,
                    )))
                case PollingSource() if source.plugin != "ws_json":
                    acquire = None
                    match adapter, item.polymarket_options:
                        case PolymarketTop10Source(), PolymarketTop10Options() as native_options:
                            acquire = bind_polymarket_acquire(
                                adapter, native_options, service=llm_service,
                                source_id=source.id, reporter=polling_reporter,
                            )
                    polling.append(OwnedPollingSource(adapter, PollBinding(
                        source.id, parsed.snapshot.config_hash, dedup, source.timeout_seconds,
                    ), source.interval_seconds, acquire=acquire))
                case _:
                    raise ConfigurationError("sources", "source execution mode is invalid")
        yield StreamingSources(tuple(polling), tuple(streaming))
        completed = True
    finally:
        failure = None if completed else sys.exception()
        closing = asyncio.create_task(resources.aclose())
        cancellation = await collect(closing)
        if failure is not None:
            raise failure
        closing.result()
        if cancellation is not None:
            raise cancellation


def _require_secrets(options: HttpOptions | WebSocketOptions, secrets: SecretProvider) -> None:
    for header, value in options.headers.items():
        if is_secret_header(header):
            try:
                secrets.get(value[len("${ENV:"):-1])
            except ConfigurationError:
                raise ConfigurationError(
                    "sources.secrets", "required source secret is unavailable",
                ) from None


def _rejected(reporter: StreamReporter, source_id: str, reason: FrameRejectionReason) -> None:
    reporter.emit(StreamReport(source_id, "frame_rejected", reason=reason))
