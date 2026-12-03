from __future__ import annotations

from typing import TYPE_CHECKING
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.acquired_work import DeferredWork
from relay_engine.application.polymarket_llm_runtime import (
    PolymarketLlmContext,
    bind_polymarket_acquire,
)
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.polymarket_rendering import (
    PolymarketRenderPlan,
    PreparedPolymarketCandidates,
)
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polymarket_llm_runtime_fixture import UnusedLlmService

if TYPE_CHECKING:
    from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
    from relay_engine.contracts.llm import LlmService
    from relay_engine.contracts.polling import PollingReporter


class PolymarketLlmBinderTests(IsolatedAsyncioTestCase):
    async def test_acquires_without_inference_when_observation_is_prepared(self) -> None:
        """Given candidates or suppression; When acquiring; Then defer all event construction."""
        prepared = PreparedPolymarketCandidates(
            PolymarketRenderPlan("Polymarket", (), 262144, 5000), "captured", "frozen",
        )
        checkpoints: list[JsonValue] = []

        async def fetch(
            source: PolymarketTop10Source, checkpoint: JsonValue,
        ) -> PreparedPolymarketCandidates | None:
            checkpoints.append(checkpoint)
            return observation

        source = PolymarketTop10Source(PolymarketSettings())
        acquire = bind_polymarket_acquire(source, PolymarketTop10Options.model_validate({
            "llm_summary": {"enabled": True, "node": "summary"},
        }), context=PolymarketLlmContext(UnusedLlmService(), "Test policy"),
            source_id="top10", reporter=None)
        assert acquire is not None
        for observation in (None, prepared):
            with (patch.object(PolymarketTop10Source, "fetch_candidates", fetch),
                  patch.object(PolymarketTop10Source, "fetch",
                               side_effect=AssertionError("ordinary fetch used"))):
                work = await acquire("before-summary")
            assert isinstance(work, DeferredWork)
            self.assertEqual(work.observed_event_count, 0 if observation is None else 1)
        self.assertEqual(checkpoints, ["before-summary", "before-summary"])

    async def test_retains_each_observation_when_completion_order_is_reversed(self) -> None:
        """Given two polls; When completing in reverse; Then use each captured observation."""
        from relay_engine.application import polymarket_summary

        observations = tuple(PreparedPolymarketCandidates(
            PolymarketRenderPlan("Polymarket", (), 262144, 5000), key, key,
        ) for key in ("first", "second"))
        pending = iter(observations)
        received: list[PreparedPolymarketCandidates] = []
        service = UnusedLlmService()

        async def fetch(
            source: PolymarketTop10Source, checkpoint: JsonValue,
        ) -> PreparedPolymarketCandidates:
            return next(pending)

        async def complete(
            observation: PreparedPolymarketCandidates, llm: LlmService,
            *, system_prompt: str, node: str,
            timeout_seconds: float, source_id: str, reporter: PollingReporter | None,
            cache: PolymarketShorteningCache | None = None,
            max_concurrency: int = 1,
        ) -> SourceBatch:
            self.assertIs(llm, service)
            self.assertIsNone(cache)
            self.assertEqual(system_prompt, "Test policy")
            self.assertEqual((node, timeout_seconds, source_id, reporter),
                             ("summary", 0.25, "top10", None))
            received.append(observation)
            return observation.original_batch

        source = PolymarketTop10Source(PolymarketSettings())
        acquire = bind_polymarket_acquire(source, PolymarketTop10Options.model_validate({
            "llm_summary": {"enabled": True, "node": "summary", "timeout_seconds": 0.25},
        }), context=PolymarketLlmContext(service, "Test policy"), source_id="top10", reporter=None)
        assert acquire is not None
        with (patch.object(PolymarketTop10Source, "fetch_candidates", fetch),
              patch.object(polymarket_summary, "shorten_observation", complete)):
            first = await acquire(None)
            second = await acquire(None)
            self.assertEqual(received, [])
            assert second.complete is not None and first.complete is not None
            self.assertEqual((await second.complete()).checkpoint, "second")
            self.assertEqual((await first.complete()).checkpoint, "first")
        self.assertEqual(received, [observations[1], observations[0]])
