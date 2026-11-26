import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal, assert_never

from relay_engine.domain.polymarket_types import ParsedMarket, ParsedParent

_MONTH_NAMES: Final = (
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
)
_MONTHS: Final = {name.casefold(): index for index, full in enumerate(_MONTH_NAMES, 1)
                 for name in (full, full[:3])}
_MONTH: Final = "(?:" + "|".join(_MONTHS) + ")"
_DATE: Final = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_TIME: Final = r"[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
_OFFSET: Final = r"[+-](?:[01][0-9]|2[0-3]):[0-5][0-9]"
_TIMESTAMP: Final = re.compile(_DATE + "T" + _TIME + "(?:Z|" + _OFFSET + ")")
_CALENDAR: Final = re.compile(
    rf"(?:{_DATE}|{_MONTH} [0-9]{{1,2}}, [0-9]{{4}}|[0-9]{{1,2}} {_MONTH} [0-9]{{4}})",
    re.IGNORECASE,
)
_QUESTION: Final = re.compile(
    r"Will (.+) (happen|occur|start|begin|end|launch|complete) (by|before) (.+)\?",
    re.IGNORECASE,
)
_UTC_SENTENCE: Final = re.compile(r"(?:^|[.!?] )All deadlines are UTC\.(?= |$)")
_ZONE: Final = (r"(?:UTC(?:[+-][0-9]{1,2}(?::?[0-9]{2})?)?|[+-][0-9]{2}:[0-9]{2}"
                r"|[A-Za-z]+/[A-Za-z_/]+|[A-Z]{2,5}|Z)")
_EXPLICIT_ZONE: Final = re.compile(
    rf"(?:(?i:(?:all )?deadlines? (?:(?:are|is|uses?)(?: in)? |timezone: ?)|timezone: ?)"
    rf"|[0-9]{{1,2}}:[0-9]{{2}}(?: (?i:AM|PM))? +"
    rf"|(?:{_DATE}(?:T{_TIME})?|(?i:{_MONTH}) [0-9]{{1,2}}, [0-9]{{4}}"
    rf"|[0-9]{{1,2}} (?i:{_MONTH}) [0-9]{{4}}) *)(?P<zone>{_ZONE})(?=[\s.!?,;)]|$)",
)


@dataclass(frozen=True, slots=True)
class AbsoluteDeadline:
    """A validated explicit deadline; calendar days retain their separate semantic scale."""

    instant: datetime
    scale: Literal["date", "timestamp"]


def parse_absolute_deadline(
    text: str, *, descriptions: tuple[str, ...], evidence: tuple[str, ...],
) -> AbsoluteDeadline | None:
    """Parse only bounded absolute forms, using all evidence to corroborate or contradict UTC."""
    try:
        if _TIMESTAMP.fullmatch(text):
            return AbsoluteDeadline(datetime.fromisoformat(text).astimezone(UTC), "timestamp")
        explicit_utc = text.endswith(" UTC")
        value = text.removesuffix(" UTC")
        if not _CALENDAR.fullmatch(value):
            return None
        zones = (match["zone"] for field in evidence for match in _EXPLICIT_ZONE.finditer(field))
        if any(zone not in {"UTC", "Z"}
               and any(char not in "+-0:" for char in zone.removeprefix("UTC"))
               for zone in zones):
            return None
        if not explicit_utc and not any(_UTC_SENTENCE.search(field) for field in descriptions):
            return None
        if re.fullmatch(_DATE, value):
            instant = datetime.fromisoformat(value).replace(tzinfo=UTC)
        else:
            first, second, year = value.replace(",", "").split()
            month, day = ((_MONTHS[first.casefold()], int(second)) if first.isalpha()
                          else (_MONTHS[second.casefold()], int(first)))
            instant = datetime(int(year), month, day, tzinfo=UTC)
        return AbsoluteDeadline(instant, "date")
    except (ValueError, OverflowError):
        return None


@dataclass(frozen=True, slots=True)
class DateNode:
    market: ParsedMarket
    deadline: AbsoluteDeadline
    inclusive: bool

    def unexpired(self, now: datetime) -> bool:
        match self.deadline.scale:
            case "date":
                today = now.astimezone(UTC).date()
                day = self.deadline.instant.date()
                return today <= day if self.inclusive else today < day
            case "timestamp":
                return (now <= self.deadline.instant if self.inclusive
                        else now < self.deadline.instant)
            case unreachable:
                assert_never(unreachable)


@dataclass(frozen=True, slots=True)
class DateFamily:
    nodes: tuple[DateNode, ...]
    valid: bool


def date_family(parent: ParsedParent) -> DateFamily | None:
    """Retain cumulative evidence when invalid nodes contradict categorical claims."""
    if parent.total_markets < 2 or parent.duplicate_market_ids:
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
    nodes: list[DateNode] = []
    signatures: set[tuple[str, str, str]] = set()
    scales: set[str] = set()
    descriptions: set[tuple[str, ...] | None] = set()
    original_descriptions: set[str | None] = set()
    instants: set[datetime] = set()
    for child in parent.markets:
        structure = child.structure
        if structure is None or structure.yes_index is None or not structure.question:
            return None
        question = _QUESTION.fullmatch(structure.question)
        if question is None:
            return None
        subject, verb, operator, raw_deadline = question.groups()
        signatures.add((subject, verb.casefold(), operator.casefold()))
        deadline = parse_absolute_deadline(
            raw_deadline, descriptions=corroboration, evidence=evidence,
        )
        if deadline is not None:
            instants.add(deadline.instant)
            scales.add(deadline.scale)
            nodes.append(DateNode(child, deadline, operator.casefold() == "by"))
        description = structure.description
        original_descriptions.add(description)
        if description is None:
            descriptions.add(None)
        else:
            spans = tuple(re.finditer(
                r"(?<!\w)" + re.escape(raw_deadline) + r"(?!\w)", description,
            ))
            if len(spans) > 1:
                return None
            descriptions.add((description[:spans[0].start()], description[spans[0].end():])
                             if spans else (description,))
    if len(signatures) != 1:
        return None
    return DateFamily(tuple(nodes), len(nodes) == parent.total_markets
                      and len(instants) == len(nodes) and len(scales) == 1
                      and (len(original_descriptions) == 1 or len(descriptions) == 1))
