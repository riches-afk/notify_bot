from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.models import SourceBatch, SourceEvent
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.polymarket_rendering import (
    ChildTitleSlot,
    ParentTitleSlot,
    PolymarketRenderPlan,
    PreparedObservation,
)

if TYPE_CHECKING:
    from relay_engine.domain.llm import LlmReply


def observation(*, oversized: bool = False) -> PreparedObservation:
    parent = ParentTitleSlot(
        1, "Who will win the 2027 French presidential election?", "unknown",
        children=(
            ChildTitleSlot(7, "Will Camille Dupont win the 2027 French presidential election?",
                           "Yes", "60.00%", False),
            ChildTitleSlot(2, "Will Alex Martin win the 2027 French presidential election?",
                           "Yes", "40.00%", False),
        ),
    )
    if oversized:
        parent = ParentTitleSlot(1, "\x01" * 5800, None)
    plan = PolymarketRenderPlan("Polymarket · TOP 10", (parent,), 262144,
                                PolymarketSettings(event_budget_bytes=600).total_text_budget)
    batch = SourceBatch(events=(SourceEvent(
        external_id="occurrence-identity", occurred_at=datetime(2026, 11, 27, tzinfo=UTC),
        content=plan.render_content(), attributes={"source": [7, 2]},
    ),), has_checkpoint=True, checkpoint={"version": 1, "revision": 3})
    return PreparedObservation(batch, plan)


def reply_text(*, unchanged: bool = False) -> str:
    prepared = observation()
    plan = prepared.render_plan
    assert plan is not None
    parent = plan.parents[0]
    return json.dumps({
        "title": parent.title if unchanged else "2027 French presidential election winner",
        "markets": [
            {"id": 7, "label": parent.children[0].label if unchanged else "Camille Dupont"},
            {"id": 2, "label": parent.children[1].label if unchanged else "Alex Martin"},
        ],
    })


def reply(
    text: str, *, complete: bool = True, finish_reason: Literal["stop", "length"] = "stop",
) -> LlmReply:
    from relay_engine.domain.llm import LlmReply

    return LlmReply(
        text=text, node="summary", model="private-model-canary",
        response_id="private-response-canary", finish_reason=finish_reason,
        complete=complete, usage=None,
    )


class Service:
    """Test service with observable admission and physical completion barriers."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None, str | None]] = []
        self.result: LlmReply | None = None
        self.error: Exception | None = None
        self.entered = asyncio.Event()
        self.cancel_requested = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()
        self.blocked = False
        self.cancellations = 0

    async def complete(
        self, prompt: str, *, system: str | None = None, node: str | None = None,
    ) -> LlmReply:
        self.calls.append((prompt, system, node))
        self.entered.set()
        try:
            if self.blocked:
                try:
                    await self.release.wait()
                except asyncio.CancelledError:
                    self.cancellations += 1
                    self.cancel_requested.set()
                    await self.release.wait()
            if self.error is not None:
                raise self.error
            assert self.result is not None, "ineligible work must not call complete"
            return self.result
        finally:
            self.finished.set()


class Reports:
    def __init__(self) -> None:
        self.items: list[PollingReport] = []

    def emit(self, report: PollingReport) -> None:
        self.items.append(report)


async def settle(service: Service, running: asyncio.Task[SourceBatch]) -> None:
    service.release.set()
    await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), 5)


def ineligible_observations() -> tuple[PreparedObservation, ...]:
    prepared = observation()
    plan = prepared.render_plan
    assert plan is not None
    return (
        replace(prepared, original_batch=SourceBatch(events=())),
        replace(prepared, render_plan=None),
        replace(prepared, render_plan=replace(plan, parents=())),
    )
