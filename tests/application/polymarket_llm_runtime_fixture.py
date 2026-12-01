from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from relay_engine.application.polling import open_polling
from relay_engine.application.polling_session import PollingSession
from relay_engine.application.polymarket_llm_runtime import (
    PolymarketLlmContext,
    open_polymarket_llm,
)
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.infrastructure.registry import Registry
from tests.application.polling_fixture import PollingFixture
from tests.application.ws_supervisor_fixture import StreamReports

if TYPE_CHECKING:
    from relay_engine.contracts.llm import LlmService
    from relay_engine.domain.llm import LlmReply


class UnusedLlmService:
    async def complete(
        self, prompt: str, *, system: str | None = None, node: str | None = None,
    ) -> LlmReply:
        raise AssertionError("context entry must not infer")


class LlmContextCapture:
    def __init__(self) -> None:
        self.calls: list[tuple[Path | None, Mapping[str, str] | None]] = []

    @asynccontextmanager
    async def __call__(
        self, parsed: ParsedConfiguration, *, registry: Registry | None = None,
        llm_service: LlmService | None = None, llm_config_path: Path | None = None,
        llm_environment: Mapping[str, str] | None = None,
    ) -> AsyncIterator[PolymarketLlmContext | None]:
        self.calls.append((llm_config_path, llm_environment))
        async with open_polymarket_llm(
            parsed, registry=registry, llm_service=llm_service,
            llm_config_path=llm_config_path, llm_environment=llm_environment,
        ) as service:
            yield service


class PolymarketLlmRuntimeFixture(PollingFixture):
    def configure_summary(self, *, enabled: bool = True, count: int = 1) -> None:
        options = PolymarketTop10Options.model_validate({
            "llm_summary": {"enabled": enabled, "node": "summary"},
        })
        source = self.parsed.config.sources[0]
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "sources": tuple(source.model_copy(update={
                "id": "feed" if index == 0 else f"feed{index}",
                "plugin": "polymarket_top10", "options": options.model_dump(mode="json"),
            }) for index in range(count)),
            "clients": (), "targets": (), "routes": (),
        }))
        if enabled:
            document: dict[str, JsonValue] = self.parsed.config.model_dump(mode="json")
            document["llm"] = {"default_node": "summary", "nodes": {"summary": {
                "base_url": "https://llm.example.invalid/v1", "model": "summary-test",
                "api_key_env": "POLYMARKET_LLM_TEST_KEY",
            }}}
            self.parsed = replace(
                self.parsed, config=type(self.parsed.config).model_validate(document),
            )
        from relay_engine.infrastructure.config import _snapshot

        self.parsed = replace(self.parsed, snapshot=_snapshot(self.parsed.config))

    @asynccontextmanager
    async def summary_scope(
        self, streaming: bool, *, service: LlmService | None = None,
        config_path: Path | None = None, registry: Registry | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> AsyncIterator[PollingSession]:
        if streaming:
            async with open_streaming(
                self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
                stream_reporter=StreamReports(), registry=registry,
                scheduler_factory=self.scheduler.factory,
                llm_service=service, llm_config_path=config_path, llm_environment=environment,
            ) as session:
                yield session
        else:
            async with open_polling(
                self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
                registry=registry, scheduler_factory=self.scheduler.factory,
                llm_service=service, llm_config_path=config_path, llm_environment=environment,
            ) as session:
                yield session
