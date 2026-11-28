from dataclasses import dataclass, field, replace

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import SourceBatch, TextContent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket_types import SummaryKind


@dataclass(frozen=True, slots=True)
class ChildTitleSlot:
    ordinal: int
    label: str = field(repr=False)
    outcome_label: str = field(repr=False)
    quote_line: str = field(repr=False)

    def render(self) -> str:
        return f"{self.label} (market-implied probabilities):\n{self.quote_line}"


@dataclass(frozen=True, slots=True)
class ParentTitleSlot:
    ordinal: int
    title: str = field(repr=False)
    kind: SummaryKind | None
    children: tuple[ChildTitleSlot, ...] = ()
    detail_lines: tuple[str, ...] = field(default=(), repr=False)

    def render(self) -> str:
        return "\n".join((f"{self.ordinal}. {self.title}", *self.detail_lines,
                          *(child.render() for child in self.children)))


@dataclass(frozen=True, slots=True)
class PolymarketRenderPlan:
    header: str = field(repr=False)
    parents: tuple[ParentTitleSlot, ...]
    max_event_bytes: int
    max_text_bytes: int = 6000

    def render_text(self) -> str:
        return "\n".join((self.header, *(parent.render() for parent in self.parents)))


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
    text = replace(plan, parents=tuple(parents)).render_text()
    if len(text.encode("utf-8")) > plan.max_text_bytes:
        raise SourceError("limit")
    event = original.events[0].model_copy(update={"content": TextContent(text=text)})
    if len(event.model_dump_json().encode("utf-8")) > plan.max_event_bytes:
        raise SourceError("limit")
    if event.content == original.events[0].content:
        return original
    return original.model_copy(update={"events": (event, *original.events[1:])})
