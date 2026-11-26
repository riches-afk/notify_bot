from decimal import Decimal
from typing import assert_never
from unicodedata import normalize

from pydantic import ValidationError

from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket_tags import has_excluded_tag
from relay_engine.domain.polymarket_templates import verified_game, verified_nominee_name
from relay_engine.domain.polymarket_types import (
    AmbiguousSummary,
    KnownSummary,
    MarketSummary,
    ParentDetails,
    ParseFailureSummary,
    PreparedPage,
    PreparedParent,
    ProbabilityQuote,
    UnknownSummary,
)
from relay_engine.domain.polymarket_wire import (
    PolymarketCorePage,
    PolymarketMarket,
    PolymarketOptional,
    RawPolymarketPage,
)


def _eligible(market: PolymarketMarket) -> bool:
    return (market.active is True and market.closed is False and market.archived is False
            and market.accepting_orders is True)


def _sports_summary(parent: PolymarketOptional) -> ParentDetails:
    candidates: list[MarketSummary] = []
    plausible = 0
    for market in parent.markets or ():
        if market.sports_market_type != "moneyline" or not _eligible(market):
            continue
        evidence = verified_game(market)
        if evidence is None:
            continue
        if parent.sport is not None and parent.sport.sport != evidence.family:
            return UnknownSummary()
        plausible += 1
        if plausible > 1:
            return AmbiguousSummary()
        if market.outcome_prices is None:
            continue
        quotes = tuple(
            ProbabilityQuote(label, price)
            for label, price in zip(evidence.labels, market.outcome_prices, strict=True)
            if price is not None
        )
        if len(quotes) != len(evidence.labels):
            continue
        candidates.append(MarketSummary("Full-game winner", quotes))
    if not candidates:
        return UnknownSummary()
    return KnownSummary(tuple(candidates), parent.volume_24hr, parent.slug,
                        total_markets=len(parent.markets or ()))


def _nomination_summary(parent: PolymarketOptional) -> ParentDetails:
    if parent.neg_risk is not True or not (parent.neg_risk_market_id or "").strip():
        return UnknownSummary()
    candidates: list[tuple[Decimal, MarketSummary]] = []
    names: set[str] = set()
    identifiers: set[str] = set()
    for market in parent.markets or ():
        if not _eligible(market):
            continue
        if market.neg_risk is not True or market.neg_risk_market_id != parent.neg_risk_market_id:
            return UnknownSummary()
        name = verified_nominee_name(market, parent.description)
        if name is None:
            return UnknownSummary()
        identity = normalize("NFC", name).strip().casefold()
        if identity in names or (market.id is not None and market.id in identifiers):
            return AmbiguousSummary()
        names.add(identity)
        if market.id is not None:
            identifiers.add(market.id)
        if market.outcomes is None or market.outcome_prices is None:
            continue
        if len(market.outcomes) != 2 or set(market.outcomes) != {"Yes", "No"}:
            return UnknownSummary()
        price = market.outcome_prices[market.outcomes.index("Yes")]
        if price is None:
            continue
        candidates.append((price, MarketSummary(name, (ProbabilityQuote("Yes", price),))))
    if not candidates:
        return UnknownSummary()
    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    return KnownSummary(tuple(market for _, market in candidates[:3]),
                        parent.volume_24hr, parent.slug,
                        total_markets=len(parent.markets or ()))


def _classify(parent: PolymarketOptional) -> ParentDetails:
    if parent.active is False or parent.closed is True or parent.archived is True:
        return UnknownSummary()
    match parent.election_type:
        case "Republican Nomination":
            return _nomination_summary(parent)
        case None:
            return _sports_summary(parent)
        case str():
            return UnknownSummary()
        case unreachable:
            assert_never(unreachable)


def prepare_page(
    document: JsonValue, *, exclude_tag_ids: frozenset[str] = frozenset(),
) -> PreparedPage:
    """Validate every core first, then report optional parse fallbacks by original ordinal."""
    cores = PolymarketCorePage.model_validate(document).root
    records = RawPolymarketPage.model_validate(document).root
    if exclude_tag_ids:
        excluded = [has_excluded_tag(record.get("tags"), exclude_tag_ids) for record in records]
        if any(excluded):
            raise SourceError("mapping") from None
    parents: list[PreparedParent] = []
    fallbacks: list[int] = []
    for ordinal, (core, record) in enumerate(zip(cores, records, strict=True), 1):
        details: ParentDetails
        try:
            optional = PolymarketOptional.model_validate(record)
        except ValidationError:
            details = ParseFailureSummary()
            fallbacks.append(ordinal)
        else:
            details = _classify(optional)
        parents.append(PreparedParent(core.id, core.title or f"Event {core.id}", details))
    return PreparedPage(tuple(parents), tuple(fallbacks))
