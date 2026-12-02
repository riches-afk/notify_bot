from datetime import datetime
from typing import assert_never

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket_classification import classify_event
from relay_engine.domain.polymarket_parsing import parse_parent
from relay_engine.domain.polymarket_tags import has_excluded_tag
from relay_engine.domain.polymarket_types import (
    ParentDetails,
    ParsedParent,
    ParseFailureSummary,
    PreparedPage,
    PreparedParent,
)
from relay_engine.domain.polymarket_wire import PolymarketCorePage, RawPolymarketPage


def prepare_page(
    document: JsonValue, *, now: datetime, exclude_tag_ids: frozenset[str] = frozenset(),
    top_n: int = 10,
) -> PreparedPage:
    """Validate all cores and enabled tags before parsing optional child details."""
    if now.utcoffset() is None:
        raise ValueConstraintError("Polymarket observation time must be aware")
    cores = PolymarketCorePage.model_validate(document, context=top_n).root
    records = RawPolymarketPage.model_validate(document).root
    if exclude_tag_ids:
        excluded = [has_excluded_tag(record.get("tags"), exclude_tag_ids) for record in records]
        if any(excluded):
            raise SourceError("mapping") from None
    parents: list[PreparedParent] = []
    fallbacks: list[int] = []
    for ordinal, (core, record) in enumerate(zip(cores, records, strict=True), 1):
        title = core.title or f"Event {core.id}"
        details: ParentDetails
        match parse_parent(record):
            case ParseFailureSummary() as failure:
                details = failure
                fallbacks.append(ordinal)
            case ParsedParent() as parsed:
                details = classify_event(parsed, parent_title=title, now=now)
                if parsed.has_parse_defects:
                    fallbacks.append(ordinal)
            case unreachable:
                assert_never(unreachable)
        parents.append(PreparedParent(core.id, title, details))
    return PreparedPage(tuple(parents), tuple(fallbacks))
