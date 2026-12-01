import json
from datetime import UTC, datetime

from relay_engine.domain.models import (
    MAX_EVENT_BYTES,
    JsonValue,
    SourceBatch,
    SourceEvent,
    TextContent,
)
from relay_engine.domain.polymarket_rendering import (
    ChildTitleSlot,
    ParentTitleSlot,
    PolymarketRenderPlan,
    PreparedObservation,
)


def parent(
    title: str = "Who will win the 2027 French presidential election?",
    labels: tuple[str, ...] = (
        "Will Camille Dupont win the 2027 French presidential election?",
        "Will Alex Martin win the 2027 French presidential election?",
    ),
) -> ParentTitleSlot:
    children = tuple(ChildTitleSlot(ordinal, label, outcome, quote) for ordinal, label,
                     outcome, quote in zip(
                          (7, 2, 11), labels, ("Yes", "No", "Up"),
                          ("  Yes: 70.00%", "  No: 60.00%", "  Up: 10.00%"),
                          strict=False,
                     ))
    return ParentTitleSlot(1, title, "unknown", children, (
        "24h volume: 123.45", "https://polymarket.com/event/frozen", "Markets shown: 2/9",
    ))


def observation(
    title: str = "Who will win the 2027 French presidential election?",
    labels: tuple[str, ...] = (
        "Will Camille Dupont win the 2027 French presidential election?",
        "Will Alex Martin win the 2027 French presidential election?",
    ),
) -> PreparedObservation:
    plan = PolymarketRenderPlan(
        "Polymarket Top 10 by 24h volume (excluding configured tags)",
        (parent(title, labels), ParentTitleSlot(2, "Unparsed title-only event", None)),
        MAX_EVENT_BYTES,
    )
    event = SourceEvent(
        external_id="polymarket-top10:v1:4:synthetic",
        occurred_at=datetime(2026, 11, 27, tzinfo=UTC),
        content=TextContent(text=plan.render_text()), attributes={"nested": ["keep", 7]},
    )
    return PreparedObservation(SourceBatch(
        events=(event,), has_checkpoint=True, checkpoint={"version": 1, "revision": 4},
    ), plan)


def reply(
    parent: ParentTitleSlot, title: str | None = None,
    labels: tuple[str, ...] | None = None,
) -> str:
    markets: list[JsonValue] = [
        {"id": child.ordinal, "label": child.label if labels is None else labels[slot]}
        for slot, child in enumerate(parent.children)
    ]
    return json.dumps({"title": parent.title if title is None else title, "markets": markets},
                      ensure_ascii=True, separators=(",", ":"))
