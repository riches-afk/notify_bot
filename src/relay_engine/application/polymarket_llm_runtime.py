from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from relay_engine.application.acquired_work import Acquire, DeferredWork
from relay_engine.contracts.llm_debug import LlmDebugSink
from relay_engine.contracts.polling import PollingReporter
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.infrastructure.polymarket_llm_config import validate_polymarket_llm_node
from relay_engine.infrastructure.polymarket_prompt import load_polymarket_prompt
from relay_engine.infrastructure.registry import Registry

if TYPE_CHECKING:
    from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
    from relay_engine.contracts.llm import LlmService
    from relay_engine.sources.polymarket_top10 import PolymarketTop10Source


@dataclass(frozen=True, slots=True)
class PolymarketLlmContext:
    service: LlmService
    system_prompt: str
    cache: PolymarketShorteningCache | None = None


@asynccontextmanager
async def open_polymarket_llm(
    parsed: ParsedConfiguration, *, registry: Registry | None = None,
    llm_service: LlmService | None = None, llm_config_path: Path | None = None,
    llm_environment: Mapping[str, str] | None = None,
    llm_debug_sink: LlmDebugSink | None = None,
) -> AsyncIterator[PolymarketLlmContext | None]:
    """Own one service for eligible native sources; supplied registries own their composition."""
    eligible = False
    if registry is None:
        for index, source in enumerate(parsed.config.sources):
            if source.enabled and source.plugin == "polymarket_top10":
                try:
                    options = PolymarketTop10Options.model_validate(deepcopy(source.options))
                except ValueError:
                    raise ConfigurationError("sources.options", "invalid source options") from None
                if options.llm_summary.enabled:
                    validate_polymarket_llm_node(parsed.config, options.llm_summary, index)
                    eligible = True
    if not eligible:
        yield None
        return

    from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache

    if llm_service is not None:
        cache = PolymarketShorteningCache(llm_service)
        try:
            yield PolymarketLlmContext(llm_service, load_polymarket_prompt(), cache)
        finally:
            cache.clear()
    else:
        if llm_config_path is None:
            raise ConfigurationError("llm_config_path", "enabled native summary requires a path")
        system_prompt = load_polymarket_prompt()
        from relay_engine.application.llm import open_llm

        context = (open_llm(llm_config_path, environment=llm_environment)
                   if llm_debug_sink is None or parsed.config.llm is None
                   or not parsed.config.llm.debug else open_llm(
                       llm_config_path, environment=llm_environment, debug_sink=llm_debug_sink,
                   ))
        async with context as service:
            cache = PolymarketShorteningCache(service)
            try:
                yield PolymarketLlmContext(service, system_prompt, cache)
            finally:
                cache.clear()


def bind_polymarket_acquire(
    source: PolymarketTop10Source, options: PolymarketTop10Options, *,
    context: PolymarketLlmContext | None, source_id: str, reporter: PollingReporter | None,
) -> Acquire | None:
    """Capture each observation inside acquisition and defer shortening until after its deadline."""
    summary = options.llm_summary
    if not summary.enabled:
        return None
    if context is None:
        raise ConfigurationError("llm_service", "enabled native summary requires a service")
    node = summary.node
    if node is None:
        raise ConfigurationError("sources.options.llm_summary.node", "explicit node is required")

    async def acquire(checkpoint: JsonValue) -> DeferredWork:
        observation = await source.fetch_candidates(checkpoint)

        async def complete() -> SourceBatch:
            if observation is None:
                return SourceBatch(events=())
            from relay_engine.application.polymarket_summary import shorten_observation

            return await shorten_observation(
                observation, context.service, system_prompt=context.system_prompt,
                node=node, timeout_seconds=summary.timeout_seconds,
                source_id=source_id, reporter=reporter, cache=context.cache,
                max_concurrency=summary.max_concurrency,
            )

        return DeferredWork(0 if observation is None else 1, complete)

    return acquire
