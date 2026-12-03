import asyncio
from datetime import UTC, datetime
from typing import Final, assert_never

from relay_engine.domain.llm import LlmError, LlmReply
from relay_engine.domain.models import MAX_EVENT_BYTES, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.polymarket_rendering import (
    ChildTitleSlot,
    ParentTitleSlot,
    PolymarketRenderPlan,
    PreparedObservation,
    PreparedPolymarketCandidates,
)
from tests.sources.polymarket_summary_fixture import assert_rich_content

HEADER: Final = "Polymarket · TOP 10"
PARENTS: Final = (
    ParentTitleSlot(
        1, "Who will win the 2027 French presidential election?", "unknown",
        children=(
            ChildTitleSlot(
                7, "Will Camille Dupont win the 2027 French presidential election?",
                "Yes", "60.00%", False,
            ),
            ChildTitleSlot(
                2, "Will Alex Martin win the 2027 French presidential election?",
                "No", "40.00%",
            ),
        ),
        detail_lines=("Vol：123.45 · Mkts：2/9",),
    ),
    ParentTitleSlot(2, "Which city will host the 2032 international games?", None),
    ParentTitleSlot(
        3, "Which team will win the 2028 continental championship?", "unknown",
        children=(
            ChildTitleSlot(
                1, "Will North City win the 2028 continental championship?",
                "Yes", "75.00%", False,
            ),
            ChildTitleSlot(
                11, "Will South Town win the 2028 continental championship?",
                "Yes", "25.00%", False,
            ),
        ),
        detail_lines=("Settlement: regulation time only",),
    ),
)
REQUESTS: Final = (
    '{"title":"Who will win the 2027 French presidential election?","markets":['
    '{"id":7,"label":"Will Camille Dupont win the 2027 French presidential election?"},'
    '{"id":2,"label":"Will Alex Martin win the 2027 French presidential election?"}]}',
    '{"title":"Which city will host the 2032 international games?","markets":[]}',
    '{"title":"Which team will win the 2028 continental championship?","markets":['
    '{"id":1,"label":"Will North City win the 2028 continental championship?"},'
    '{"id":11,"label":"Will South Town win the 2028 continental championship?"}]}',
)
REPLIES: Final = (
    '{"title":"2027 French election winner","markets":['
    '{"id":7,"label":"Camille Dupont"},{"id":2,"label":"Alex Martin"}]}',
    '{"title":"2032 host city","markets":[]}',
    '{"title":"2028 championship winner","markets":['
    '{"id":1,"label":"North City"},{"id":11,"label":"South Town"}]}',
)
SHORT_BLOCKS: Final = (
    "01 · 2027 French election winner\nVol：123.45 · Mkts：2/9\n"
    "- Camille Dupont — 60.00%\n- Alex Martin — No 40.00%",
    "02 · 2032 host city",
    "03 · 2028 championship winner\nSettlement: regulation time only\n"
    "- North City — 75.00%\n- South Town — 25.00%",
)
ORIGINAL_SECOND: Final = "02 · Which city will host the 2032 international games?"
ORIGINAL_FIRST: Final = (
    "01 · Who will win the 2027 French presidential election?\n"
    "Vol：123.45 · Mkts：2/9\n"
    "- Will Camille Dupont win the 2027 French presidential election? — 60.00%\n"
    "- Will Alex Martin win the 2027 French presidential election? — No 40.00%"
)
ORIGINAL_THIRD: Final = (
    "03 · Which team will win the 2028 continental championship?\n"
    "Settlement: regulation time only\n"
    "- Will North City win the 2028 continental championship? — 75.00%\n"
    "- Will South Town win the 2028 continental championship? — 25.00%"
)


def expected_batch(text: str) -> SourceBatch:
    return SourceBatch(
        events=(SourceEvent(
            external_id="polymarket-top10:v1:9:per-parent-fixture",
            occurred_at=datetime(2026, 11, 27, tzinfo=UTC),
            content=TextContent(text=text),
            attributes={"parent_ids": ["election", "games", "championship"],
                        "selection": {"shown": 3, "excluded_tags": ["21"]}},
        ),),
        has_checkpoint=True,
        checkpoint={"version": 1, "revision": 9,
                    "ordered_ids": ["election", "games", "championship"]},
    )


def observation(parents: tuple[ParentTitleSlot, ...] = PARENTS) -> PreparedObservation:
    plan = PolymarketRenderPlan(HEADER, parents, MAX_EVENT_BYTES,
                                PolymarketSettings().total_text_budget)
    batch = expected_batch(plan.render_text())
    event = batch.events[0].model_copy(update={"content": plan.render_content()})
    return PreparedObservation(batch.model_copy(update={"events": (event,)}), plan)


def assert_expected_batch(batch: SourceBatch, text: str) -> None:
    assert len(batch.events) == 1
    content = assert_rich_content(batch.events[0].content, text)
    expected = expected_batch(text)
    assert batch == expected.model_copy(update={"events": (
        expected.events[0].model_copy(update={"content": content}),
    )})


def prepared_candidates(prepared: PreparedObservation) -> PreparedPolymarketCandidates:
    assert prepared.render_plan is not None
    event, = prepared.original_batch.events
    assert event.external_id is not None
    return PreparedPolymarketCandidates(
        prepared.render_plan, event.external_id, prepared.original_batch.checkpoint,
    )


class RecordingService:
    """Record external requests while consuming independent, predetermined outcomes."""

    def __init__(self, outcomes: tuple[LlmReply | LlmError, ...]) -> None:
        self.outcomes = outcomes
        self.calls: list[tuple[str, str | None, str | None]] = []

    async def complete(
        self, prompt: str, *, system: str | None = None, node: str | None = None,
    ) -> LlmReply:
        index = len(self.calls)
        self.calls.append((prompt, system, node))
        outcome = self.outcomes[index]
        match outcome:
            case LlmReply():
                return outcome
            case LlmError():
                raise outcome
            case unreachable:
                assert_never(unreachable)


class GatedRecordingService(RecordingService):
    def __init__(self, outcomes: tuple[LlmReply | LlmError, ...]) -> None:
        super().__init__(outcomes)
        self.entered = asyncio.Event()
        self.cancel_requested = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()

    async def complete(
        self, prompt: str, *, system: str | None = None, node: str | None = None,
    ) -> LlmReply:
        index = len(self.calls)
        outcome = await super().complete(prompt, system=system, node=node)
        if index != 1:
            return outcome
        self.entered.set()
        try:
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancel_requested.set()
                await self.release.wait()
        finally:
            self.finished.set()
        return outcome


async def settle_gated(service: GatedRecordingService, running: asyncio.Task[SourceBatch]) -> None:
    service.release.set()
    await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), 5)
