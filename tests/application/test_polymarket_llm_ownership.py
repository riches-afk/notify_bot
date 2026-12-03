from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.polymarket_rendering import (
    PolymarketRenderPlan,
    PreparedPolymarketCandidates,
)
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.dispatcher_fixture import turn
from tests.application.polymarket_llm_runtime_fixture import (
    PolymarketLlmRuntimeFixture,
    UnusedLlmService,
)

if TYPE_CHECKING:
    from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
    from relay_engine.contracts.llm import LlmService
    from relay_engine.contracts.polling import PollingReporter


class PolymarketLlmOwnershipTests(PolymarketLlmRuntimeFixture):
    async def test_shares_one_owner_and_exact_environment_when_multiple_sources_are_enabled(
        self,
    ) -> None:
        """Given two sources; When owning a service; Then preserve None and empty mappings."""
        from relay_engine.application import llm

        self.configure_summary(count=2)
        path = self.path.with_suffix(".yaml")
        service = UnusedLlmService()
        calls: list[tuple[Path, Mapping[str, str] | None]] = []
        closed: list[bool] = []

        @asynccontextmanager
        async def opener(
            config_path: Path, *, environment: Mapping[str, str] | None = None,
        ) -> AsyncIterator[LlmService]:
            calls.append((config_path, environment))
            try:
                yield service
            finally:
                closed.append(True)

        environments: tuple[Mapping[str, str] | None, ...] = (None, {})
        for streaming in (False, True):
            for environment in environments:
                with (self.subTest(streaming=streaming, environment=environment),
                      patch.object(llm, "open_llm", opener)):
                    async with self.summary_scope(
                        streaming, config_path=path, environment=environment,
                    ) as session:
                        self.assertEqual(len(session._sources), 2)
                        self.assertEqual(len(calls), len(closed) + 1)
                        self.assertIs(calls[-1][1], environment)
                        self.assertEqual(calls[-1][0], path)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(closed), 4)

    async def test_preserves_preflight_error_when_owned_service_rejects_credentials(self) -> None:
        """Given rejected credentials; When either session enters; Then create no source/DB."""
        from relay_engine.application import llm

        self.configure_summary()
        failure = ConfigurationError("llm", "credential preflight rejected")
        path = self.path.with_suffix(".yaml")
        for streaming in (False, True):
            with (self.subTest(streaming=streaming),
                  patch.object(llm, "open_llm", side_effect=failure),
                  patch("relay_engine.application.polymarket_factory.PolymarketTop10Factory.create",
                        side_effect=AssertionError("source constructed before LLM preflight")),
                  self.assertRaises(ConfigurationError) as raised):
                async with self.summary_scope(streaming, config_path=path):
                    self.fail("credential rejection reached caller")
            self.assertIs(raised.exception, failure)
            self.assertFalse(self.path.exists())

    async def test_closes_service_after_completion_drain_when_session_is_cancelled(self) -> None:
        """Given held completion; When repeatedly cancelling close; Then keep its service alive."""
        from relay_engine.application import llm, polymarket_summary

        self.configure_summary()
        service = UnusedLlmService()
        entered, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        observation = PreparedPolymarketCandidates(
            PolymarketRenderPlan("Polymarket", (), 262144, 5000),
            "owned", "after-summary",
        )

        @asynccontextmanager
        async def opener(
            path: Path, *, environment: Mapping[str, str] | None = None,
        ) -> AsyncIterator[LlmService]:
            try:
                yield service
            finally:
                closed.set()

        async def fetch(
            source: PolymarketTop10Source, checkpoint: JsonValue,
        ) -> PreparedPolymarketCandidates:
            return observation

        async def complete(
            acquired: PreparedPolymarketCandidates, received: LlmService,
            *, system_prompt: str, node: str,
            timeout_seconds: float, source_id: str, reporter: PollingReporter | None,
            cache: PolymarketShorteningCache | None = None,
            max_concurrency: int = 1,
        ) -> SourceBatch:
            self.assertIs(acquired, observation)
            self.assertIs(received, service)
            self.assertIsNotNone(cache)
            entered.set()
            await release.wait()
            return acquired.original_batch

        for streaming in (False, True):
            entered.clear()
            release.clear()
            closed.clear()
            self.scheduler.paused.clear()
            with (self.subTest(streaming=streaming),
                  patch.object(llm, "open_llm", opener),
                  patch.object(polymarket_summary, "shorten_observation", complete),
                  patch.object(PolymarketTop10Source, "fetch_candidates", fetch)):
                context = self.summary_scope(streaming, config_path=self.path.with_suffix(".yaml"))
                session = await context.__aenter__()
                self.assertFalse(entered.is_set())
                running = await self.start(session)
                polling = asyncio.create_task(self.scheduler.jobs[-1].operation())
                await asyncio.wait_for(entered.wait(), 5)
                closing = asyncio.create_task(context.__aexit__(None, None, None))
                try:
                    await asyncio.wait_for(self.scheduler.paused.wait(), 5)
                    for _ in range(2):
                        closing.cancel()
                        await turn()
                        self.assertFalse(closed.is_set())
                        self.assertFalse(closing.done())
                finally:
                    release.set()
                    await polling
                    await running
                    with self.assertRaises(asyncio.CancelledError):
                        await closing
                self.assertTrue(closed.is_set())
