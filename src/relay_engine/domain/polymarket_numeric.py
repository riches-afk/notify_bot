import re
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Final

from relay_engine.domain.polymarket_dates import AbsoluteDeadline, parse_absolute_deadline
from relay_engine.domain.polymarket_types import ParsedMarket, ParsedParent

_NUMBER: Final = r"[+-]?(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)"
_RESERVED: Final = r"%|bps|basis points"
_QUANTITY: Final = re.compile(
    rf"(?:(?P<currency>[$\u20ac\u00a3\u00a5])\s*)?(?P<number>{_NUMBER})"
    rf"(?:\s*(?P<reserved>{_RESERVED})"
    rf"|(?P<multiplier>[kmb])(?=$|\s)(?:\s+(?P<scaled_unit>{_RESERVED}|[a-z]+))?"
    r"|\s+(?P<unit>[a-z]+))?",
    re.IGNORECASE | re.ASCII,
)
_MULTIPLIERS: Final = {"": Decimal(1), "k": Decimal(1000),
                       "m": Decimal(1000000), "b": Decimal(1000000000)}
_QUESTION: Final = re.compile(
    r"Will (?P<subject>.+?) (?:(?P<state>be|finish|close) "
    r"(?P<comparison>above|over|more than|at least|below|under|less than|at most)"
    r"|(?P<cross>exceed|fall below)|(?P<attain>reach|hit) (?P<bound>at least|at most)) "
    r"(?P<quantity>.+?) (?P<temporal>on|by) (?P<deadline>.+)\?",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Quantity:
    value: Decimal
    unit: str | None


def parse_quantity(text: str) -> Quantity | None:
    """Full-match tokens before Decimal arithmetic; only multiplier case is normalized."""
    match = _QUANTITY.fullmatch(text)
    if match is None:
        return None
    unit = match["reserved"] or match["scaled_unit"] or match["unit"]
    currency = match["currency"]
    if currency is not None and unit is not None:
        return None
    number = match["number"].replace(",", "")
    multiplier = (match["multiplier"] or "").lower()
    with localcontext() as context:
        context.prec = len(number) + 9
        value = Decimal(number) * _MULTIPLIERS[multiplier]
    return Quantity(value, currency or unit)


@dataclass(frozen=True, slots=True)
class NumericNode:
    market: ParsedMarket
    quantity: Quantity


@dataclass(frozen=True, slots=True)
class NumericFamily:
    nodes: tuple[NumericNode, ...]
    valid: bool


def numeric_family(parent: ParsedParent) -> NumericFamily | None:
    """Retain numeric grammar evidence even when mixed/duplicate nodes invalidate selection."""
    if parent.total_markets < 2:
        return None
    evidence = tuple(text for child in parent.markets if child.structure is not None
                     for text in (child.structure.question, child.structure.description,
                                  child.structure.group_item_title) if text is not None)
    if parent.description is not None:
        evidence += (parent.description,)
    corroboration = tuple(
        child.structure.description for child in parent.markets
        if child.structure is not None and child.structure.description is not None
    )
    if parent.description is not None:
        corroboration += (parent.description,)
    nodes: list[NumericNode] = []
    signatures: set[tuple[str, str, str, str, str | None, AbsoluteDeadline]] = set()
    descriptions: set[tuple[str, ...] | None] = set()
    original_descriptions: set[str | None] = set()
    thresholds: set[Decimal] = set()
    recognized = False
    complete = not parent.duplicate_market_ids
    for child in parent.markets:
        structure = child.structure
        if structure is None or structure.yes_index is None or not structure.question:
            complete = False
            continue
        question = _QUESTION.fullmatch(structure.question)
        if question is None:
            complete = False
            continue
        recognized = True
        temporal = question["temporal"].casefold()
        if question["attain"] is not None and temporal != "by":
            complete = False
        raw_quantity = question["quantity"]
        quantity = parse_quantity(raw_quantity)
        deadline = parse_absolute_deadline(
            question["deadline"], descriptions=corroboration, evidence=evidence,
        )
        if quantity is not None and deadline is not None:
            verb = question["state"] or question["cross"] or question["attain"]
            operator = question["comparison"] or question["bound"] or ""
            signatures.add((question["subject"], verb.casefold(), operator.casefold(),
                            temporal, quantity.unit, deadline))
            thresholds.add(quantity.value)
            nodes.append(NumericNode(child, quantity))
        description = structure.description
        original_descriptions.add(description)
        if description is None:
            descriptions.add(None)
        else:
            spans = tuple(re.finditer(
                r"(?<!\w)" + re.escape(raw_quantity) + r"(?!\w|[.,][0-9])", description,
            ))
            if len(spans) > 1:
                complete = False
            descriptions.add((description[:spans[0].start()], description[spans[0].end():])
                             if spans else (description,))
    if not recognized:
        return None
    return NumericFamily(tuple(nodes), complete and len(nodes) == parent.total_markets
                         and len(thresholds) == len(nodes) and len(signatures) == 1
                         and (len(original_descriptions) == 1 or len(descriptions) == 1))
