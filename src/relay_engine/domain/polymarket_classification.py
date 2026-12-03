import re
from datetime import datetime
from decimal import Decimal, localcontext
from typing import assert_never

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polymarket_dates import date_family
from relay_engine.domain.polymarket_numeric import numeric_family
from relay_engine.domain.polymarket_types import (
    GenericSummary,
    MarketSummary,
    ParsedParent,
    SummaryKind,
)


def _variable_span(text: str, label: str) -> tuple[str, str] | None:
    matches = tuple(re.finditer(r"(?<!\w)" + re.escape(label) + r"(?!\w)", text, re.IGNORECASE))
    if len(matches) != 1:
        return None
    match = matches[0]
    return text[:match.start()], text[match.end():]


def _categorical(parent: ParsedParent) -> bool:
    if (parent.total_markets < 2 or parent.duplicate_market_ids
            or parent.neg_risk is not True or not parent.neg_risk_market_id):
        return False
    labels: set[str] = set()
    questions: set[tuple[str, str]] = set()
    descriptions: set[tuple[str, ...] | None] = set()
    original_descriptions: set[str | None] = set()
    for child in parent.markets:
        structure = child.structure
        if (structure is None or structure.yes_index is None or not structure.question
                or not structure.group_item_title or structure.neg_risk is not True
                or structure.neg_risk_market_id != parent.neg_risk_market_id):
            return False
        label = structure.group_item_title
        if label.casefold() in labels:
            return False
        labels.add(label.casefold())
        question = _variable_span(structure.question, label)
        if question is None or not "".join(question).strip():
            return False
        questions.add(question)
        description = structure.description
        original_descriptions.add(description)
        if description is None:
            descriptions.add(None)
        else:
            occurrences = tuple(re.finditer(
                r"(?<!\w)" + re.escape(label) + r"(?!\w)", description, re.IGNORECASE,
            ))
            if len(occurrences) > 1:
                return False
            descriptions.add(_variable_span(description, label) if occurrences else (description,))
    return len(questions) == 1 and (len(original_descriptions) == 1 or len(descriptions) == 1)


def classify_event(parent: ParsedParent, *, now: datetime, parent_title: str) -> GenericSummary:
    """Recognize original structure before choosing eligible, fully quoted representatives."""
    if now.utcoffset() is None:
        raise ValueConstraintError("Polymarket observation time must be aware")
    kind: SummaryKind = "unknown"
    selected: list[MarketSummary] = []
    candidates = tuple(
        child for child in parent.markets
        if child.status_eligible and child.quotes is not None
        and child.id not in parent.duplicate_market_ids
    )
    if parent.total_markets == 1:
        child = parent.markets[0]
        structure = child.structure
        if structure is not None and structure.yes_index is not None:
            kind = "binary"
            if child in candidates:
                assert child.quotes is not None
                selected.append(MarketSummary(
                    child.ordinal, child.id,
                    structure.group_item_title or structure.question or parent_title,
                    child.quotes[structure.yes_index], show_outcome_label=False,
                ))
    else:
        dates = date_family(parent)
        numeric = numeric_family(parent)
        categorical = _categorical(parent)
        nested_conflict = (dates is not None or numeric is not None) and (
            parent.neg_risk is True or any(child.structure is not None
                                          and child.structure.neg_risk is True
                                          for child in parent.markets)
        )
        interpretations = sum((dates is not None, numeric is not None, categorical))
        unique = interpretations == 1 and not nested_conflict
        if dates is not None and dates.valid and unique:
            kind = "date_ladder"
            for node in sorted(dates.nodes, key=lambda node: node.deadline.instant):
                child = node.market
                if child in candidates and node.unexpired(now):
                    assert child.structure is not None and child.quotes is not None
                    assert child.structure.yes_index is not None and child.structure.question
                    selected.append(MarketSummary(
                        child.ordinal, child.id, child.structure.question,
                        child.quotes[child.structure.yes_index], show_outcome_label=False,
                    ))
        elif numeric is not None and numeric.valid and unique:
            kind = "numeric_ladder"
            thresholds: list[tuple[Decimal, MarketSummary]] = []
            for numeric_node in numeric.nodes:
                child = numeric_node.market
                if child in candidates:
                    assert child.structure is not None and child.quotes is not None
                    assert child.structure.yes_index is not None and child.structure.question
                    thresholds.append((numeric_node.quantity.value, MarketSummary(
                        child.ordinal, child.id, child.structure.question,
                        child.quotes[child.structure.yes_index], show_outcome_label=False,
                    )))
            thresholds.sort(key=lambda pair: (pair[0], pair[1].ordinal))
            if thresholds:
                with localcontext() as context:
                    context.prec = max(1 if market.quote.price.is_zero()
                                       else len(market.quote.price.as_tuple().digits)
                                       - market.quote.price.adjusted() + 1
                                       for _, market in thresholds)
                    pivot = min(range(len(thresholds)), key=lambda index: (
                        abs(thresholds[index][1].quote.price - Decimal("0.5")),
                        thresholds[index][0], thresholds[index][1].ordinal,
                    ))
                width = min(3, len(thresholds))
                start = max(0, min(pivot - 1, len(thresholds) - width))
                selected.extend(market for _, market in thresholds[start:start + width])
        elif categorical and unique:
            kind = "categorical"
    match kind:
        case "categorical":
            for child in candidates:
                assert child.quotes is not None and child.structure is not None
                assert child.structure.yes_index is not None and child.structure.group_item_title
                selected.append(MarketSummary(
                    child.ordinal, child.id, child.structure.group_item_title,
                    child.quotes[child.structure.yes_index], show_outcome_label=False,
                ))
            selected.sort(key=lambda market: market.quote.price, reverse=True)
            markets = tuple(selected[:3])
        case "binary" | "date_ladder" | "numeric_ladder":
            markets = tuple(selected[:3])
        case "unknown":
            ranked = sorted(candidates, key=lambda child: (
                child.volume_24hr is None, -(child.volume_24hr or 0), child.ordinal,
            ))
            for child in ranked:
                assert child.quotes is not None
                structure = child.structure
                if structure is not None and structure.question is not None:
                    yes_index = structure.yes_index
                    quote = (child.quotes[yes_index] if yes_index is not None
                             else max(child.quotes, key=lambda quote: quote.price))
                    selected.append(MarketSummary(
                        child.ordinal, child.id, structure.question, quote,
                        show_outcome_label=yes_index is None,
                    ))
            if all(child.structure is not None and child.structure.yes_index is not None
                   for child in parent.markets):
                selected.sort(key=lambda market: market.quote.price, reverse=True)
            markets = tuple(selected[:3])
        case unreachable:
            assert_never(unreachable)
    return GenericSummary(
        kind, markets if parent.details_allowed else (),
        parent.total_markets, parent.eligible_markets, parent.volume_24hr, parent.slug,
    )
