from re import fullmatch

from relay_engine.domain.processing_trace import (
    MAX_TRACE_DECISIONS,
    ProcessingTrace,
    ProcessorDecision,
    RouteDecision,
    RouteDecisionCode,
)
from relay_engine.domain.routing_errors import RoutingErrorCode


class TraceBuffer:
    def __init__(self, limit: int) -> None:
        self.limit = min(limit, MAX_TRACE_DECISIONS)
        self.decisions: list[RouteDecision | ProcessorDecision] = []
        self.omitted = 0
        self.route_id: str | None = None

    def select_route(self, route_id: str) -> None:
        if len(self.decisions) < self.limit:
            self.route_id = route_id if fullmatch(r"[A-Za-z0-9_-]{1,128}", route_id) else None

    def reserve(self) -> bool:
        if len(self.decisions) < self.limit:
            return True
        self.omitted += 1
        return False

    def route(
        self, code: RouteDecisionCode, intent_count: int = 0,
        error_code: RoutingErrorCode | None = None,
    ) -> None:
        if self.reserve():
            self.decisions.append(RouteDecision(self.route_id, code, intent_count, error_code))

    def snapshot(self) -> ProcessingTrace:
        return ProcessingTrace(tuple(self.decisions), self.omitted)
