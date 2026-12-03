import json
from dataclasses import dataclass, field, replace
from typing import assert_never

from pydantic import ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import (
    JsonValue,
    SourceBatch,
    SourceEvent,
    TextContent,
    TextPresentation,
    TextSpan,
)
from relay_engine.domain.polling import SourceFinalizationError
from relay_engine.domain.polymarket_types import SummaryKind


@dataclass(frozen=True, slots=True)
class ChildTitleSlot:
    ordinal: int
    label: str = field(repr=False)
    outcome_label: str = field(repr=False)
    probability_text: str = field(repr=False)
    show_outcome_label: bool = True

    def render_spans(self) -> tuple[TextSpan, ...]:
        outcome = f"{self.outcome_label} " if self.show_outcome_label else ""
        return (TextSpan(text=f"\n- {self.label} — {outcome}"),
                TextSpan(text=self.probability_text, bold=True))


@dataclass(frozen=True, slots=True)
class ParentTitleSlot:
    ordinal: int
    title: str = field(repr=False)
    kind: SummaryKind | None
    children: tuple[ChildTitleSlot, ...] = ()
    detail_lines: tuple[str, ...] = field(default=(), repr=False)
    url: str | None = field(default=None, repr=False)

    def render_spans(self) -> tuple[TextSpan, ...]:
        return (
            TextSpan(text=f"\n\n{self.ordinal:02d} · "),
            TextSpan(text=self.title, bold=True, url=self.url),
            *(TextSpan(text=f"\n{line}") for line in self.detail_lines),
            *(span for child in self.children for span in child.render_spans()),
        )


@dataclass(frozen=True, slots=True)
class PolymarketRenderPlan:
    header: str = field(repr=False)
    parents: tuple[ParentTitleSlot, ...]
    max_event_bytes: int
    max_text_bytes: int
    empty_message: str = "No active events available."

    def render_content(self) -> TextContent:
        presentation = TextPresentation(spans=(
            TextSpan(text=self.header, bold=True),
            *(span for parent in self.parents for span in parent.render_spans()),
            *((TextSpan(text=f"\n\n{self.empty_message}"),) if not self.parents else ()),
        ))
        return TextContent(text=presentation.render_text(), presentation=presentation)

    def render_text(self) -> str:
        return self.render_content().text


@dataclass(frozen=True, slots=True)
class PreparedObservation:
    original_batch: SourceBatch = field(repr=False)
    render_plan: PolymarketRenderPlan | None


@dataclass(frozen=True, slots=True)
class PreparedPolymarketCandidates:
    render_plan: PolymarketRenderPlan
    external_id: str
    checkpoint: JsonValue = field(repr=False)

    @property
    def original_batch(self) -> SourceBatch:
        return SourceBatch(
            events=(allocate_plan(self.render_plan, self.external_id),),
            has_checkpoint=True, checkpoint=self.checkpoint,
        )


@dataclass(frozen=True, slots=True)
class ChildTitleReplacement:
    ordinal: int
    label: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ParentTitleReplacement:
    ordinal: int
    title: str = field(repr=False)
    children: tuple[ChildTitleReplacement, ...]


def render_replacements(
    observation: PreparedObservation | PreparedPolymarketCandidates,
    replacements: tuple[ParentTitleReplacement, ...],
) -> SourceBatch:
    """Apply complete title replacements before allocating whole detail blocks."""
    plan = observation.render_plan
    if plan is None:
        return observation.original_batch
    if tuple(item.ordinal for item in replacements) != tuple(
        parent.ordinal for parent in plan.parents
    ):
        raise ValueConstraintError("Polymarket parent replacement slots do not match")
    parents: list[ParentTitleSlot] = []
    for parent, replacement in zip(plan.parents, replacements, strict=True):
        if tuple(item.ordinal for item in replacement.children) != tuple(
            child.ordinal for child in parent.children
        ):
            raise ValueConstraintError("Polymarket child replacement slots do not match")
        children = tuple(replace(child, label=title.label) for child, title in zip(
            parent.children, replacement.children, strict=True,
        ))
        parents.append(replace(parent, title=replacement.title, children=children))
    replaced = replace(plan, parents=tuple(parents))
    match observation:
        case PreparedObservation(original_batch=original):
            metadata: SourceEvent | str = original.events[0]
        case PreparedPolymarketCandidates(external_id=identifier):
            metadata = identifier
        case unreachable:
            assert_never(unreachable)
    event = allocate_plan(replaced, metadata)
    match observation:
        case PreparedObservation(original_batch=original):
            if event.content == original.events[0].content:
                return original
            return original.model_copy(update={"events": (event, *original.events[1:])})
        case PreparedPolymarketCandidates(checkpoint=checkpoint):
            return SourceBatch(events=(event,), has_checkpoint=True, checkpoint=checkpoint)
        case unreachable:
            assert_never(unreachable)


def replacement_expands_base(parent: ParentTitleSlot, replacement: ParentTitleReplacement) -> bool:
    original = json.dumps(parent.title, ensure_ascii=False)
    changed = json.dumps(replacement.title, ensure_ascii=False)
    return (len(replacement.title.encode("utf-8")) > len(parent.title.encode("utf-8"))
            or len(changed.encode("utf-8")) > len(original.encode("utf-8")))


def allocate_plan(plan: PolymarketRenderPlan, metadata: SourceEvent | str) -> SourceEvent:
    admitted = replace(plan, parents=tuple(
        replace(parent, children=(), detail_lines=()) for parent in plan.parents
    ))
    event = _render_event(admitted, metadata)
    for position, parent in enumerate(plan.parents):
        candidate = replace(admitted, parents=(
            *admitted.parents[:position], parent, *admitted.parents[position + 1:],
        ))
        try:
            expanded = _render_event(candidate, metadata)
        except SourceFinalizationError:
            continue
        admitted, event = candidate, expanded
    return event


def _render_event(plan: PolymarketRenderPlan, metadata: SourceEvent | str) -> SourceEvent:
    content = plan.render_content()
    if len(content.text.encode("utf-8")) > plan.max_text_bytes:
        raise SourceFinalizationError()
    try:
        match metadata:
            case str():
                event = SourceEvent(external_id=metadata, content=content)
            case SourceEvent():
                event = SourceEvent(
                    external_id=metadata.external_id, occurred_at=metadata.occurred_at,
                    content=content, attributes=metadata.attributes,
                )
            case unreachable:
                assert_never(unreachable)
    except ValidationError:
        raise SourceFinalizationError() from None
    if len(event.model_dump_json().encode("utf-8")) > plan.max_event_bytes:
        raise SourceFinalizationError()
    return event
