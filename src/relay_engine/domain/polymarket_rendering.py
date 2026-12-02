from dataclasses import dataclass, field, replace

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import SourceBatch, TextContent, TextPresentation, TextSpan
from relay_engine.domain.polling import SourceError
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
    max_text_bytes: int = 6000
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
class ChildTitleReplacement:
    ordinal: int
    label: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ParentTitleReplacement:
    ordinal: int
    title: str = field(repr=False)
    children: tuple[ChildTitleReplacement, ...]


def render_replacements(
    observation: PreparedObservation, replacements: tuple[ParentTitleReplacement, ...],
) -> SourceBatch:
    """Replace validated titles in frozen slots; size failures raise SourceError('limit')."""
    plan = observation.render_plan
    original = observation.original_batch
    if plan is None:
        return original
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
    content = replace(plan, parents=tuple(parents)).render_content()
    if len(content.text.encode("utf-8")) > plan.max_text_bytes:
        raise SourceError("limit")
    event = original.events[0].model_copy(update={"content": content})
    if len(event.model_dump_json().encode("utf-8")) > plan.max_event_bytes:
        raise SourceError("limit")
    if event.content == original.events[0].content:
        return original
    return original.model_copy(update={"events": (event, *original.events[1:])})
