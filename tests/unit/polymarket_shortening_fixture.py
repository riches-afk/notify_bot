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


def observation(
    title: str = "Who will win the 2027 French presidential election?",
    labels: tuple[str, ...] = (
        "Will Camille Dupont win the 2027 French presidential election?",
        "Will Alex Martin win the 2027 French presidential election?",
    ),
) -> PreparedObservation:
    children = tuple(ChildTitleSlot(ordinal, label, outcome, quote) for ordinal, label,
                     outcome, quote in zip(
                          (7, 2, 11), labels, ("Yes", "No", "Up"),
                          ("  Yes: 70.00%", "  No: 60.00%", "  Up: 10.00%"),
                          strict=False,
                     ))
    plan = PolymarketRenderPlan(
        "Polymarket Top 10 by 24h volume (excluding configured tags)",
        (ParentTitleSlot(1, title, "unknown", children, (
            "24h volume: 123.45", "https://polymarket.com/event/frozen", "Markets shown: 2/9",
        )), ParentTitleSlot(2, "Unparsed title-only event", None)), MAX_EVENT_BYTES,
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
    prepared: PreparedObservation, title: str | None = None,
    labels: tuple[str, ...] | None = None,
) -> str:
    plan = prepared.render_plan
    assert plan is not None
    parents: list[JsonValue] = []
    for index, parent in enumerate(plan.parents):
        children: list[JsonValue] = [
            {"ordinal": child.ordinal, "label": child.label if labels is None else labels[slot]}
            for slot, child in enumerate(parent.children)
        ]
        parents.append({
            "ordinal": parent.ordinal,
            "title": title if index == 0 and title is not None else parent.title,
            "children": children,
        })
    return json.dumps({"version": 1, "parents": parents}, ensure_ascii=True, separators=(",", ":"))
