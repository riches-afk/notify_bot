from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

type SummaryKind = Literal["binary", "categorical", "date_ladder", "numeric_ladder", "unknown"]

@dataclass(frozen=True, slots=True)
class ProbabilityQuote:
    label: str
    price: Decimal


@dataclass(frozen=True, slots=True)
class MarketSummary:
    ordinal: int
    id: str | None
    heading: str
    quote: ProbabilityQuote
    show_outcome_label: bool = True


@dataclass(frozen=True, slots=True)
class GenericSummary:
    kind: SummaryKind
    markets: tuple[MarketSummary, ...]
    total_markets: int
    eligible_markets: int
    volume_24hr: float | None
    slug: str | None


@dataclass(frozen=True, slots=True)
class ParseFailureSummary:
    pass


type ParentDetails = GenericSummary | ParseFailureSummary


@dataclass(frozen=True, slots=True)
class PreparedParent:
    id: str
    title: str
    details: ParentDetails


@dataclass(frozen=True, slots=True)
class PreparedPage:
    parents: tuple[PreparedParent, ...]
    parse_fallbacks: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class OutcomeLabel:
    display: str
    identity: str


@dataclass(frozen=True, slots=True)
class MarketStructure:
    question: str | None
    description: str | None
    group_item_title: str | None
    neg_risk: bool | None
    neg_risk_market_id: str | None
    outcomes: tuple[OutcomeLabel, ...]

    @property
    def yes_index(self) -> int | None:
        identities = tuple(label.identity for label in self.outcomes)
        if len(identities) == 2 and set(identities) == {"yes", "no"}:
            return identities.index("yes")
        return None


type MarketParseIssue = Literal[
    "market", "id", "status", "structure", "outcomes", "outcomePrices", "volume24hr",
]


@dataclass(frozen=True, slots=True)
class ParsedMarket:
    ordinal: int
    id: str | None
    structure: MarketStructure | None
    quotes: tuple[ProbabilityQuote, ...] | None
    status_eligible: bool
    volume_24hr: float | None
    issues: tuple[MarketParseIssue, ...]


@dataclass(frozen=True, slots=True)
class ParsedParent:
    markets: tuple[ParsedMarket, ...]
    duplicate_market_ids: frozenset[str]
    slug: str | None
    volume_24hr: float | None
    description: str | None
    details_allowed: bool
    neg_risk: bool | None
    neg_risk_market_id: str | None

    @property
    def total_markets(self) -> int:
        return len(self.markets)

    @property
    def eligible_markets(self) -> int:
        return sum(
            child.status_eligible and child.quotes is not None
            and child.id not in self.duplicate_market_ids
            for child in self.markets
        )

    @property
    def has_parse_defects(self) -> bool:
        return any(child.issues for child in self.markets)
