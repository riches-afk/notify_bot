import asyncio
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.llm import LlmReply
from relay_engine.domain.models import SourceBatch
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    PARENTS,
    REPLIES,
    SHORT_BLOCKS,
    assert_expected_batch,
    observation,
)
from tests.application.polymarket_summary_llm_fixture import Reports, Service, reply


class PairedService:
    def __init__(self) -> None:
        self.calls = 0
        self.services = (Service(), Service())
        for service, text in zip(self.services, (
            REPLIES[0], REPLIES[0].replace("2027 French election winner", "Election results"),
        ), strict=True):
            service.blocked, service.result = True, reply(text)

    async def complete(
        self, prompt: str, *, system: str | None = None, node: str | None = None,
    ) -> LlmReply:
        index = self.calls
        self.calls += 1
        return await self.services[min(index, 1)].complete(prompt, system=system, node=node)


async def settle_pair(service: PairedService, tasks: tuple[asyncio.Task[SourceBatch], ...]) -> None:
    for gate in service.services:
        gate.release.set()
    await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)


class PolymarketShorteningCacheConcurrencyTests(IsolatedAsyncioTestCase):
    async def test_keeps_cold_misses_independent_when_identical_calls_overlap(self) -> None:
        # Given two independently gated responses for one initially cold exact input.
        prepared, service, reports = observation((PARENTS[0],)), PairedService(), Reports()
        cache = PolymarketShorteningCache(service)
        before = asyncio.all_tasks()
        running = tuple(asyncio.create_task(shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=10,
            source_id="feed", reporter=reports, cache=cache,
        )) for _ in range(2))
        self.addAsyncCleanup(settle_pair, service, running)
        # When both misses reach the provider before either publishes, then finish in order.
        for gate in service.services:
            await asyncio.wait_for(gate.entered.wait(), 5)
        service.services[0].release.set()
        first = await asyncio.wait_for(running[0], 5)
        self.assertFalse(running[1].done())
        service.services[1].release.set()
        second = await asyncio.wait_for(running[1], 5)
        cached = await shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        # Then each caller owns its reply and the last validated publication serves later hits.
        assert_expected_batch(first, HEADER + "\n\n" + SHORT_BLOCKS[0])
        assert_expected_batch(second, HEADER + "\n\n" + SHORT_BLOCKS[0].replace(
            "2027 French election winner", "Election results",
        ))
        self.assertEqual(cached, second)
        self.assertEqual(service.calls, 2)
        self.assertEqual(reports.items, [])
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_other_miss_when_one_concurrent_caller_is_cancelled(self) -> None:
        # Given concurrent misses whose provider lifetimes are separately gated.
        prepared, service, reports = observation((PARENTS[0],)), PairedService(), Reports()
        cache = PolymarketShorteningCache(service)
        before = asyncio.all_tasks()
        running = tuple(asyncio.create_task(shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=10,
            source_id="feed", reporter=reports, cache=cache,
        )) for _ in range(2))
        self.addAsyncCleanup(settle_pair, service, running)
        for gate in service.services:
            await asyncio.wait_for(gate.entered.wait(), 5)
        # When one caller cancels and drains its valid late reply while the other remains active.
        running[0].cancel()
        await asyncio.wait_for(service.services[0].cancel_requested.wait(), 5)
        service.services[0].release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(running[0], 5)
        self.assertFalse(service.services[1].cancel_requested.is_set())
        self.assertFalse(running[1].done())
        service.services[1].release.set()
        result = await asyncio.wait_for(running[1], 5)
        cached = await shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        # Then the independent caller succeeds and its result becomes reusable without extra work.
        assert_expected_batch(result, HEADER + "\n\n" + SHORT_BLOCKS[0].replace(
            "2027 French election winner", "Election results",
        ))
        self.assertEqual(cached, result)
        self.assertEqual(service.calls, 2)
        self.assertEqual(reports.items, [])
        self.assertEqual(asyncio.all_tasks(), before)
