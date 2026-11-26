from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

type SportsFamily = Literal["nfl", "nba", "cbb"]


@dataclass(frozen=True, slots=True)
class GameWinnerEvidence:
    family: SportsFamily
    labels: tuple[str, str]


@dataclass(frozen=True, slots=True)
class ProbabilityQuote:
    label: str
    price: Decimal


@dataclass(frozen=True, slots=True)
class MarketSummary:
    heading: str
    quotes: tuple[ProbabilityQuote, ...]


@dataclass(frozen=True, slots=True)
class KnownSummary:
    markets: tuple[MarketSummary, ...]
    volume_24hr: float | None
    slug: str | None
    total_markets: int


@dataclass(frozen=True, slots=True)
class UnknownSummary:
    pass


@dataclass(frozen=True, slots=True)
class AmbiguousSummary:
    pass


@dataclass(frozen=True, slots=True)
class ParseFailureSummary:
    pass


type ParentDetails = KnownSummary | UnknownSummary | AmbiguousSummary | ParseFailureSummary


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
