from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Protocol, assert_never, runtime_checkable

from relay_engine.application.acquired_work import Acquire
from relay_engine.application.delivery_cleanup import drain
from relay_engine.application.network_runtime import preflight_network
from relay_engine.application.polymarket_factory import (
    PolymarketTop10Factory,
    report_parse_fallback,
)
from relay_engine.application.polymarket_llm_runtime import bind_polymarket_acquire
from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.application.source_registry import source_registry
from relay_engine.contracts.plugins import PluginAdapter, SourcePluginCapabilities
from relay_engine.contracts.polling import PollingReporter
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.source import PollingSource
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.inbox import ContentWindowDedup, DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import MAX_EVENT_BYTES
from relay_engine.domain.polling import PollBinding
from relay_engine.domain.polymarket import PolymarketSettings, validate_polymarket_policy
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.config_schema import SourceConfig
from relay_engine.infrastructure.plugin_schemas import HttpOptions, PolymarketTop10Options
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.source_credentials import is_secret_header
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source

if TYPE_CHECKING:
    from relay_engine.contracts.llm import LlmService


@dataclass(frozen=True, slots=True)
class OwnedPollingSource:
    source: PollingSource
    binding: PollBinding
    interval_seconds: int
    acquire: Acquire | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class _PreparedSource:
    create: Callable[[], PluginAdapter]
    binding: PollBinding
    interval_seconds: int
    polymarket_options: PolymarketTop10Options | None


@runtime_checkable
class _Closeable(Protocol):
    async def aclose(self) -> None: ...


@asynccontextmanager
async def open_source_runtime(
    parsed: ParsedConfiguration, *, secrets: SecretProvider, registry: Registry | None = None,
    max_decoded_response_bytes: int = 33_554_432,
    max_event_bytes: int = MAX_EVENT_BYTES,
    reporter: PollingReporter | None = None,
    llm_service: LlmService | None = None,
) -> AsyncIterator[tuple[OwnedPollingSource, ...]]:
    proxy = preflight_network(parsed.config, secrets=secrets, registry=registry)
    for value, maximum in ((max_decoded_response_bytes, 33_554_432),
                           (max_event_bytes, MAX_EVENT_BYTES)):
        if type(value) is not int or not 0 < value <= maximum:
            raise ValueConstraintError("source byte limit must be a positive supported integer")
    event_limit = min(max_event_bytes, parsed.config.engine.max_event_bytes)
    supplied_registry = registry is not None
    selected_registry = source_registry() if registry is None else registry
    if len({source.id for source in parsed.config.sources}) != len(parsed.config.sources):
        raise ConfigurationError("sources", "duplicate source id")
    prepared = []
    for source in parsed.config.sources:
        if not source.enabled:
            continue
        if source.plugin == "ws_json":
            raise ConfigurationError("sources.plugin", "websocket execution is unsupported")
        if source.plugin == "polymarket_top10":
            validate_polymarket_policy(source.interval_seconds)
        binding = PollBinding(source.id, parsed.snapshot.config_hash, _dedup(source),
                              source.timeout_seconds)
        polymarket_options: PolymarketTop10Options | None = None
        if not supplied_registry and source.plugin == "http_json_poll":
            factory = HttpJsonPollFactory(
                secrets, timeout_seconds=source.timeout_seconds,
                max_event_bytes=event_limit,
                max_batch_events=parsed.config.engine.max_batch_events,
                max_decoded_response_bytes=max_decoded_response_bytes,
                proxy=proxy,
            )
            try:
                options = HttpOptions.model_validate(deepcopy(source.options))
            except ValueError:
                raise ConfigurationError("sources.options", "invalid source options") from None
            factory.execution_settings(options)
            _require_secrets(options, secrets)
            create: Callable[[], PluginAdapter] = partial(factory.create, options)
        elif not supplied_registry and source.plugin == "polymarket_top10":
            polymarket_factory = PolymarketTop10Factory(PolymarketSettings(
                timeout_seconds=source.timeout_seconds,
                max_event_bytes=event_limit,
                max_decoded_response_bytes=max_decoded_response_bytes,
                proxy=proxy,
            ), on_parse_fallback=(None if reporter is None else partial(
                report_parse_fallback, reporter, source.id,
            )))
            try:
                polymarket_options = PolymarketTop10Options.model_validate(deepcopy(source.options))
            except ValueError:
                raise ConfigurationError("sources.options", "invalid source options") from None
            create = partial(polymarket_factory.create, polymarket_options)
        else:
            create = _custom_source(source, selected_registry, secrets)
        prepared.append(_PreparedSource(
            create, binding, source.interval_seconds, polymarket_options,
        ))
    resources = AsyncExitStack()
    try:
        owned = []
        for configured in prepared:
            adapter = configured.create()
            if isinstance(adapter, _Closeable):
                resources.push_async_callback(adapter.aclose)
            if not isinstance(adapter, PollingSource):
                raise ConfigurationError("sources", "plugin does not implement polling")
            acquire = None
            match adapter, configured.polymarket_options:
                case PolymarketTop10Source(), PolymarketTop10Options() as native_options:
                    acquire = bind_polymarket_acquire(
                        adapter, native_options, service=llm_service,
                        source_id=configured.binding.source_id, reporter=reporter,
                    )
            owned.append(OwnedPollingSource(
                adapter, configured.binding, configured.interval_seconds,
                acquire=acquire,
            ))
        yield tuple(owned)
    finally:
        await drain(resources.aclose())


def _custom_source(
    source: SourceConfig, registry: Registry, secrets: SecretProvider,
) -> Callable[[], PluginAdapter]:
    try:
        plugin = registry.get("sources", source.plugin)
    except ConfigurationError:
        raise ConfigurationError("sources.plugin", "source plugin is unavailable") from None
    if (plugin.schema_only or plugin.factory is None or plugin.api_version != 1
            or not isinstance(plugin.capabilities, SourcePluginCapabilities)):
        raise ConfigurationError("sources.plugin", "source plugin is not executable")
    try:
        options = plugin.options_schema.model_validate(deepcopy(source.options))
    except ValueError:
        raise ConfigurationError("sources.options", "invalid source options") from None
    match options:
        case HttpOptions():
            _require_secrets(options, secrets)
        case _:
            pass
    return partial(plugin.factory, options)


def _require_secrets(options: HttpOptions, secrets: SecretProvider) -> None:
    for header, value in options.headers.items():
        if is_secret_header(header):
            try:
                secrets.get(value[len("${ENV:"):-1])
            except ConfigurationError:
                raise ConfigurationError(
                    "sources.secrets", "required source secret is unavailable",
                ) from None


def _dedup(source: SourceConfig) -> DedupPolicy:
    if source.plugin == "polymarket_top10":
        try:
            options = PolymarketTop10Options.model_validate(deepcopy(source.options))
        except ValueError:
            raise ConfigurationError("sources.options", "invalid source options") from None
        if options.debug:
            return ExternalIdDedup()
    match source.dedup.mode:
        case "external_id":
            return ExternalIdDedup()
        case "content_window":
            if source.dedup.window_seconds is None:
                raise ConfigurationError("sources.dedup", "content window is required")
            return ContentWindowDedup(source.dedup.window_seconds)
        case unreachable:
            assert_never(unreachable)
