from dataclasses import dataclass
from typing import Final, Literal

from relay_engine.domain.models import ContentKind
from relay_engine.domain.routing_errors import RoutingErrorCode

MAX_TRACE_DECISIONS: Final = 256

type RouteDecisionCode = Literal["source_skip", "predicate_skip", "drop", "fanout", "error"]
type ProcessorDecisionCode = Literal["keep", "drop", "error"]


@dataclass(frozen=True, slots=True)
class RouteDecision:
    route_id: str | None
    code: RouteDecisionCode
    intent_count: int = 0
    error_code: RoutingErrorCode | None = None


@dataclass(frozen=True, slots=True)
class ProcessorDecision:
    ordinal: int
    code: ProcessorDecisionCode
    input_kind: ContentKind
    output_kind: ContentKind | None = None
    route_id: str | None = None
    error_code: RoutingErrorCode | None = None


@dataclass(frozen=True, slots=True)
class ProcessingTrace:
    decisions: tuple[RouteDecision | ProcessorDecision, ...]
    omitted: int = 0
