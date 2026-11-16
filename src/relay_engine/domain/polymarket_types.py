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
