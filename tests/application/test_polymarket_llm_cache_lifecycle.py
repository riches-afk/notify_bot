import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
from relay_engine.contracts.llm import LlmService
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.dispatcher_fixture import turn
from tests.application.polymarket_llm_runtime_fixture import PolymarketLlmRuntimeFixture
from tests.application.polymarket_per_event_fixture import (
    PARENTS,
    REPLIES,
    observation,
    prepared_candidates,
)
from tests.application.polymarket_summary_llm_fixture import Service, reply


class PolymarketLlmCacheLifecycleTests(PolymarketLlmRuntimeFixture):
    async def test_discards_after_drain_and_starts_cold_when_native_session_reopens(self) -> None:
        # Given an owned or borrowed service reused by successive native sessions.
        self.configure_summary()
        service = Service()
        caches: list[PolymarketShorteningCache] = []
        closed: list[bool] = []

        def cache_for(received: LlmService) -> PolymarketShorteningCache:
            cache = PolymarketShorteningCache(received)
            caches.append(cache)
            return cache

        def assert_discarded() -> None:
            for prompt, system, node in service.calls:
                assert system is not None and node is not None
                self.assertIsNone(caches[-1].get((node, system, prompt)))

        @asynccontextmanager
        async def opener(
            path: Path, *, environment: Mapping[str, str] | None = None,
        ) -> AsyncIterator[LlmService]:
            try:
                yield service
            finally:
                self.assertTrue(service.finished.is_set())
                assert_discarded()
                closed.append(True)

        for streaming in (False, True):
            for borrowed in (False, True):
                with self.subTest(streaming=streaming, borrowed=borrowed):
                    service.calls.clear()
                    service.blocked = False
                    service.release.clear()
                    service.result = reply(REPLIES[0])
                    caches.clear()
                    closed.clear()
                    warm = prepared_candidates(observation((PARENTS[0],)))
                    blocked = prepared_candidates(observation((PARENTS[1],)))
                    self.scheduler.paused.clear()
                    with (patch("relay_engine.application.polymarket_shortening_cache."
                                "PolymarketShorteningCache", side_effect=cache_for),
                          patch("relay_engine.application.llm.open_llm", opener),
                          patch.object(PolymarketTop10Source, "fetch_candidates",
                                       side_effect=(warm, blocked, warm))):
                        context = self.summary_scope(
                            streaming, service=service if borrowed else None,
                            config_path=self.path.with_suffix(".yaml"),
                        )
                        session = await context.__aenter__()
                        acquire = session._sources[0]._acquire
                        assert acquire is not None
                        work = await acquire(None)
                        assert work.complete is not None
                        await work.complete()
                        prompt, system, node = service.calls[0]
                        assert system is not None and node is not None
                        warm_key = (node, system, prompt)
                        self.assertIsNotNone(caches[0].get(warm_key))
                        service.result, service.blocked = reply(REPLIES[1]), True
                        service.entered.clear()
                        service.finished.clear()
                        running = await self.start(session)
                        polling = asyncio.create_task(self.scheduler.jobs[-1].operation())
                        await asyncio.wait_for(service.entered.wait(), 5)
                        # When repeated close cancellation waits for an active completion to drain.
                        closing = asyncio.create_task(context.__aexit__(None, None, None))
                        try:
                            await asyncio.wait_for(self.scheduler.paused.wait(), 5)
                            for _ in range(2):
                                closing.cancel()
                                await turn()
                                self.assertFalse(closing.done())
                                self.assertFalse(service.finished.is_set())
                                self.assertEqual(closed, [])
                                self.assertIsNotNone(caches[0].get(warm_key))
                        finally:
                            service.release.set()
                            await polling
                            await running
                            with self.assertRaises(asyncio.CancelledError):
                                await closing
                        # Then disposal follows drain and precedes owned closure; reopening is cold.
                        self.assertTrue(service.finished.is_set())
                        assert_discarded()
                        self.assertEqual(len(closed), int(not borrowed))
                        service.blocked, service.result = False, reply(REPLIES[0])
                        async with self.summary_scope(
                            streaming, service=service if borrowed else None,
                            config_path=self.path.with_suffix(".yaml"),
                        ) as reopened:
                            acquire = reopened._sources[0]._acquire
                            assert acquire is not None
                            work = await acquire(None)
                            assert work.complete is not None
                            await work.complete()
                            self.assertEqual(len(service.calls), 3)
                            self.assertEqual(len(caches), 2)
                            self.assertIsNot(caches[0], caches[1])
                        assert_discarded()
                        self.assertEqual(len(closed), 0 if borrowed else 2)
