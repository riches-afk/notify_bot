from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from relay_engine.application.polymarket_llm_runtime import (
    PolymarketLlmContext,
    bind_polymarket_acquire,
)
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.polymarket_rendering import ParentTitleSlot, PreparedPolymarketCandidates
from relay_engine.infrastructure.llm_service import open_llm_service
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polymarket_per_event_fixture import (
    HEADER,
    observation,
    prepared_candidates,
)
from tests.infrastructure.llm_fixture import (
    Gate,
    Response,
    choice,
    completion,
    entered,
    llm_server,
    node,
    resolved,
    trust_loopback,
)
from tests.sources.polymarket_summary_fixture import digest_text

if TYPE_CHECKING:
    from relay_engine.contracts.llm import LlmService
    from relay_engine.domain.llm import LlmReply


class AdmissionProbe:
    """Measure overlapping binder calls while delegating native node admission unchanged."""

    def __init__(self, service: LlmService, expected: int) -> None:
        self.service = service
        self.expected = expected
        self.active = 0
        self.peak = 0
        self.ready = asyncio.Event()

    async def complete(
        self, prompt: str, *, system: str | None = None, node: str | None = None,
    ) -> LlmReply:
        self.active += 1
        self.peak = max(self.peak, self.active)
        if self.active == self.expected:
            self.ready.set()
        try:
            return await self.service.complete(prompt, system=system, node=node)
        finally:
            self.active -= 1


@pytest.mark.parametrize(("source_limit", "node_limit"), ((None, 4), (2, 4), (2, 1)))
def test_bounds_real_shortening_when_source_and_node_limits_differ(
    monkeypatch: pytest.MonkeyPatch, source_limit: int | None, node_limit: int,
) -> None:
    # Given three visible parents and independently configured source and native node limits.
    parents = tuple(ParentTitleSlot(index, f"Original event title {index}", None)
                    for index in range(1, 4))
    prepared = observation(parents)
    summary: dict[str, JsonValue] = {
        "enabled": True, "node": "primary", "timeout_seconds": 30,
    }
    if source_limit is not None:
        summary["max_concurrency"] = source_limit
    options = PolymarketTop10Options.model_validate({"llm_summary": summary})
    source = PolymarketTop10Source(PolymarketSettings())
    expected = 1 if source_limit is None else source_limit

    async def fetch(
        source: PolymarketTop10Source, checkpoint: JsonValue,
    ) -> PreparedPolymarketCandidates:
        return prepared_candidates(prepared)

    monkeypatch.setattr(PolymarketTop10Source, "fetch_candidates", fetch)
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        gates = tuple(Gate() for _ in parents)
        body = completion(choices=choice(message={
            "role": "assistant", "content": json.dumps({"title": "Short", "markets": []}),
        }))
        for gate in gates:
            server.enqueue(Response(body, gate=gate))

        async def exercise() -> tuple[SourceBatch, int]:
            configured = resolved({"primary": node(server, max_concurrency=node_limit)})
            async with open_llm_service(configured) as service:
                probe = AdmissionProbe(service, expected)
                acquire = bind_polymarket_acquire(
                    source, options, context=PolymarketLlmContext(probe, "Test policy"),
                    source_id="top10", reporter=None,
                )
                assert acquire is not None
                work = await acquire(None)
                assert work.complete is not None
                running = asyncio.create_task(work.complete())
                try:
                    await asyncio.wait_for(probe.ready.wait(), 5)
                    for gate in gates[:min(expected, node_limit)]:
                        await entered(gate)
                    assert sum(gate.entered.is_set() for gate in gates) == min(expected, node_limit)
                finally:
                    for gate in gates:
                        gate.release.set()
                    await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), 5)
                return running.result(), probe.peak

        # When the binder completes through real shortening, native service and loopback SDK I/O.
        result, peak = asyncio.run(exercise())

    # Then source admission honors its own cap and all parents retain their ordered output slots.
    assert peak == expected
    assert digest_text(result) == HEADER + "".join(
        f"\n\n{index:02d} \u00b7 Short" for index in range(1, 4)
    )
    assert result.checkpoint == prepared.original_batch.checkpoint
    assert result.events[0].external_id == prepared.original_batch.events[0].external_id
