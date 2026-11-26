import json
from collections import Counter
from decimal import Decimal
from typing import Annotated, Final, assert_never
from unicodedata import normalize

from pydantic import ConfigDict, Field, TypeAdapter, ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polymarket_types import (
    MarketParseIssue,
    MarketStructure,
    OutcomeLabel,
    ParsedMarket,
    ParsedParent,
    ParseFailureSummary,
    ProbabilityQuote,
)
from relay_engine.domain.polymarket_wire import (
    PolymarketHeader,
    PolymarketPrice,
    PolymarketStatus,
    PolymarketStructure,
)

_ARRAY: Final = TypeAdapter(list[JsonValue], config=ConfigDict(strict=True))
_ID: Final = TypeAdapter(str | None, config=ConfigDict(strict=True))
_PRICE: Final = TypeAdapter(PolymarketPrice)
_VOLUME: Final = TypeAdapter(
    Annotated[float | None, Field(ge=0, allow_inf_nan=False)], config=ConfigDict(strict=True),
)


def _text(value: str | None) -> str | None:
    if value is None:
        return None
    return " ".join(normalize("NFC", value).split()) or None


def _identifier(value: str | None) -> str | None:
    if value is None:
        return None
    return normalize("NFC", value).strip() or None


def _array(value: JsonValue, *, decimal_numbers: bool = False) -> tuple[JsonValue, ...] | None:
    match value:
        case None:
            return None
        case list():
            return tuple(value)
        case str() if decimal_numbers:
            decoded: JsonValue = json.loads(value, parse_float=str, parse_int=str)
            return tuple(_ARRAY.validate_python(decoded))
        case str():
            return tuple(_ARRAY.validate_json(value))
        case bool() | int() | float() | dict():
            raise ValueConstraintError("Polymarket array must be direct or encoded once")
        case unreachable:
            assert_never(unreachable)


def _labels(value: JsonValue) -> tuple[OutcomeLabel, ...] | None:
    values = _array(value)
    if values is None:
        return None
    labels: list[OutcomeLabel] = []
    for item in values:
        match item:
            case str() if item.strip():
                labels.append(OutcomeLabel(item.strip(), normalize("NFC", item).strip().casefold()))
            case str() | bool() | int() | float() | None | list() | dict():
                raise ValueConstraintError("Polymarket outcome must be a nonblank string")
            case unreachable:
                assert_never(unreachable)
    if len(labels) < 2 or len({label.identity for label in labels}) != len(labels):
        raise ValueConstraintError("Polymarket outcomes must contain distinct labels")
    return tuple(labels)


def _prices(value: JsonValue) -> tuple[Decimal | None, ...] | None:
    values = _array(value, decimal_numbers=True)
    if values is None:
        return None
    prices: list[Decimal | None] = []
    for item in values:
        match item:
            case None:
                prices.append(None)
            case bool() | list() | dict():
                raise ValueConstraintError("Polymarket price must be a decimal string or number")
            case str() | int() | float():
                prices.append(_PRICE.validate_python(str(item)))
            case unreachable:
                assert_never(unreachable)
    return tuple(prices)


def _market(value: JsonValue, ordinal: int) -> ParsedMarket:
    match value:
        case dict():
            record = value
        case str() | int() | float() | bool() | None | list():
            return ParsedMarket(ordinal, None, None, None, False, None, ("market",))
        case unreachable:
            assert_never(unreachable)
    issues: list[MarketParseIssue] = []
    try:
        identifier = _identifier(_ID.validate_python(record.get("id")))
    except ValidationError:
        identifier = None
        issues.append("id")
    try:
        status = PolymarketStatus.model_validate(record)
    except ValidationError:
        status_eligible = False
        issues.append("status")
    else:
        status_eligible = (status.active is True and status.closed is False
                           and status.archived is False and status.accepting_orders is True)
    try:
        metadata = PolymarketStructure.model_validate(record)
    except ValidationError:
        metadata = None
        issues.append("structure")
    try:
        labels = _labels(record.get("outcomes"))
    except (ValidationError, ValueConstraintError):
        labels = None
        issues.append("outcomes")
    try:
        prices = _prices(record.get("outcomePrices"))
    except (ValidationError, ValueConstraintError, json.JSONDecodeError, RecursionError):
        prices = None
        issues.append("outcomePrices")
    quotes = None
    if labels is not None and prices is not None:
        if len(labels) != len(prices):
            issues.append("outcomePrices")
        elif all(price is not None for price in prices):
            quotes = tuple(
                ProbabilityQuote(label.display, price)
                for label, price in zip(labels, prices, strict=True) if price is not None
            )
    try:
        volume = _VOLUME.validate_python(record.get("volume24hr"))
    except ValidationError:
        volume = None
        issues.append("volume24hr")
    structure = None
    if metadata is not None and labels is not None:
        structure = MarketStructure(
            question=_text(metadata.question), description=_text(metadata.description),
            group_item_title=_text(metadata.group_item_title), neg_risk=metadata.neg_risk,
            neg_risk_market_id=_identifier(metadata.neg_risk_market_id), outcomes=labels,
        )
    return ParsedMarket(
        ordinal, identifier, structure, quotes, status_eligible, volume, tuple(issues),
    )


def parse_parent(record: dict[str, JsonValue]) -> ParsedParent | ParseFailureSummary:
    """Parse optional evidence after core validation, retaining every original child slot."""
    try:
        header = PolymarketHeader.model_validate(record)
    except ValidationError:
        return ParseFailureSummary()
    markets: tuple[ParsedMarket, ...]
    match record.get("markets"):
        case None:
            markets = ()
        case list() as children:
            markets = tuple(_market(child, ordinal) for ordinal, child in enumerate(children, 1))
        case str() | int() | float() | bool() | dict():
            return ParseFailureSummary()
        case unreachable:
            assert_never(unreachable)
    identifiers = Counter(child.id for child in markets if child.id is not None)
    return ParsedParent(
        markets=markets,
        duplicate_market_ids=frozenset(identifier for identifier, count in identifiers.items()
                                       if count > 1),
        slug=header.slug, volume_24hr=header.volume_24hr, description=_text(header.description),
        details_allowed=(header.active is not False and header.closed is not True
                         and header.archived is not True),
        neg_risk=header.neg_risk, neg_risk_market_id=_identifier(header.neg_risk_market_id),
    )
