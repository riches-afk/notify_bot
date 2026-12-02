import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.polymarket_shortening_cache import PolymarketShorteningCache
from relay_engine.application.polymarket_summary import shorten_observation
from relay_engine.domain.polymarket_rendering import ParentTitleSlot
from relay_engine.domain.polymarket_shortening import build_shortening_prompt
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    PARENTS,
    REPLIES,
    SHORT_BLOCKS,
    assert_expected_batch,
    observation,
)
from tests.application.polymarket_summary_llm_fixture import (
    Reports,
    Service,
    reply,
    settle,
)
from tests.application.polymarket_summary_llm_fixture import (
    observation as single_observation,
)


class PolymarketShorteningCacheLifecycleTests(IsolatedAsyncioTestCase):
    async def test_retries_when_timeout_or_cancellation_cleanup_returns_valid_late_reply(
        self,
    ) -> None:
        # Given a provider that suppresses cancellation and returns a structurally valid result.
        for external in (False, True):
            with self.subTest(external=external):
                prepared, service, reports = observation((PARENTS[0],)), Service(), Reports()
                service.blocked, service.result = True, reply(REPLIES[0])
                cache = PolymarketShorteningCache(service)
                before = asyncio.all_tasks()
                running = asyncio.create_task(shorten_observation(
                    prepared, service, system_prompt="policy", node="summary",
                    timeout_seconds=10 if external else 0.01,
                    source_id="feed", reporter=reports, cache=cache,
                ))
                self.addAsyncCleanup(settle, service, running)
                # When cancellation physically drains a valid late reply before another attempt.
                try:
                    await asyncio.wait_for(service.entered.wait(), 5)
                    if external:
                        running.cancel()
                    await asyncio.wait_for(service.cancel_requested.wait(), 5)
                    self.assertFalse(running.done())
                finally:
                    service.release.set()
                if external:
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(running, 5)
                else:
                    self.assertIs(await asyncio.wait_for(running, 5), prepared.original_batch)
                service.blocked = False
                service.result = reply(REPLIES[0].replace(
                    "2027 French election winner", "Election results",
                ))
                results = [await shorten_observation(
                    prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
                    source_id="feed", reporter=reports, cache=cache,
                ) for _ in range(2)]
                # Then the late result never wins; the fresh success is called once and reused.
                for result in results:
                    assert_expected_batch(result, HEADER + "\n\n" + SHORT_BLOCKS[0].replace(
                        "2027 French election winner", "Election results",
                    ))
                self.assertEqual((len(service.calls), service.cancellations), (2, 1))
                self.assertEqual([item.detail.failure_code for item in reports.items
                                  if item.detail is not None], [] if external else ["call_timeout"])
                self.assertTrue(service.finished.is_set())
                self.assertEqual(asyncio.all_tasks(), before)

    async def test_keeps_hit_inside_timeout_when_prompt_build_consumes_current_budget(self) -> None:
        # Given a warm cache and a real prompt builder that exhausts the next call's budget.
        prepared, service, reports = observation((PARENTS[0],)), Service(), Reports()
        service.result = reply(REPLIES[0])
        cache = PolymarketShorteningCache(service)
        await shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        loop = asyncio.get_running_loop()
        monotonic, elapsed = loop.time, 0.0

        def build(parent: ParentTitleSlot, *, system_prompt: str) -> str:
            nonlocal elapsed
            elapsed = 2.0
            return build_shortening_prompt(parent, system_prompt=system_prompt)

        # When the identical cache key is built after the per-parent deadline has elapsed.
        with (patch.object(loop, "time", side_effect=lambda: monotonic() + elapsed), patch(
            "relay_engine.domain.polymarket_shortening.build_shortening_prompt", build,
        )):
            result = await shorten_observation(
                prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
                source_id="feed", reporter=reports, cache=cache,
            )
        # Then even a hit follows timeout fallback without another provider call.
        self.assertIs(result, prepared.original_batch)
        self.assertEqual(len(service.calls), 1)
        report, = reports.items
        assert report.detail is not None
        self.assertEqual(report.detail.failure_code, "call_timeout")

    async def test_rejects_input_without_service_admission_when_cached_mode_exceeds_input_cap(
        self,
    ) -> None:
        # Given a real oversized request and a cache-enabled service with no available reply.
        prepared, service, reports = single_observation(oversized=True), Service(), Reports()
        cache = PolymarketShorteningCache(service)
        # When the existing prompt builder validates its actual serialized input.
        result = await shorten_observation(
            prepared, service, system_prompt="policy", node="summary", timeout_seconds=1,
            source_id="feed", reporter=reports, cache=cache,
        )
        # Then the input failure remains a per-parent fallback with no provider work.
        self.assertIs(result, prepared.original_batch)
        self.assertEqual(service.calls, [])
        report, = reports.items
        assert report.detail is not None
        self.assertEqual(report.detail.failure_code, "input_limit")
