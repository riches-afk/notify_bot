from dataclasses import replace
from typing import Literal, assert_never

from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.domain.diagnostics import (
    DiagnosticCorrelation,
    DiagnosticMeasurements,
    DiagnosticReason,
    RoutingDetail,
    bounded_identifier,
)
from relay_engine.domain.models import InboundMessage
from relay_engine.domain.processing_evaluation import (
    RoutingEvaluation,
    RoutingFailed,
    RoutingReturned,
)
from relay_engine.domain.processing_trace import ProcessorDecision, RouteDecision
from relay_engine.domain.routing_errors import RoutingErrorCode


def _reason(code: RoutingErrorCode | None) -> DiagnosticReason | None:
    match code:
        case "snapshot_missing" | "snapshot_incompatible":
            return "snapshot"
        case "plugin_incompatible":
            return "destination"
        case (
            "processor_input_kind" | "template_missing_field"
            | "processor_failed" | "plugin_missing"
        ):
            return "processor"
        case None:
            return None
        case unreachable:
            assert_never(unreachable)


class RoutingDiagnostics:
    """Emit post-evaluation observations, not processor spans or durable transition totals.

    Processor changed flags describe kind changes only. route/unknown/limit counts omitted
    trace decisions, not unexecuted routes. fanout/storage counts requested intents on a
    normal completion-port ACK, not inserted deliveries; route/storage ACKs failure writes.
    """

    def __init__(self, observer: DiagnosticObserver, event: InboundMessage) -> None:
        self._observer = observer
        self._correlation = DiagnosticCorrelation(
            source_id=bounded_identifier(event.source_id), event_id=bounded_identifier(event.id),
        )

    def snapshot(self, outcome: Literal["succeeded", "failed"]) -> None:
        self._emit(RoutingDetail("snapshot", outcome, "snapshot"))

    def evaluated(self, result: RoutingEvaluation, duration_ms: int) -> None:
        measurements = DiagnosticMeasurements(duration_ms=duration_ms)
        match result:
            case RoutingReturned():
                self._emit(RoutingDetail("route", measurements=measurements))
            case RoutingFailed(error=error):
                self._emit(RoutingDetail("route", "failed", _reason(error.code), measurements))
            case unexpected_result:
                assert_never(unexpected_result)
        if result.trace is None:
            return
        for decision in result.trace.decisions:
            match decision:
                case ProcessorDecision():
                    match decision.code:
                        case "keep":
                            detail = RoutingDetail("processor", measurements=DiagnosticMeasurements(
                                content_kind=decision.output_kind,
                                changed=decision.input_kind != decision.output_kind,
                            ))
                        case "drop":
                            detail = RoutingDetail("processor", "skipped", "filtered",
                                                   DiagnosticMeasurements(
                                                       content_kind=decision.input_kind,
                                                   ))
                        case "error":
                            detail = RoutingDetail("processor", "failed", "processor",
                                                   DiagnosticMeasurements(
                                                       content_kind=decision.input_kind,
                                                   ))
                        case unexpected_processor_code:
                            assert_never(unexpected_processor_code)
                    self._emit(detail, route_id=decision.route_id, ordinal=decision.ordinal)
                case RouteDecision():
                    match decision.code:
                        case "source_skip" | "predicate_skip" | "drop":
                            detail = RoutingDetail("route", "skipped", "filtered")
                        case "fanout":
                            detail = RoutingDetail("fanout", reason="request",
                                                   measurements=DiagnosticMeasurements(
                                                       item_count=decision.intent_count,
                                                   ))
                        case "error":
                            detail = RoutingDetail("route", "failed", _reason(decision.error_code))
                        case unexpected_route_code:
                            assert_never(unexpected_route_code)
                    self._emit(detail, route_id=decision.route_id)
                case unexpected_decision:
                    assert_never(unexpected_decision)
        if result.trace.omitted:
            self._emit(RoutingDetail("route", "unknown", "limit", DiagnosticMeasurements(
                item_count=result.trace.omitted,
            )))

    def acknowledged(self, intent_count: int | None = None) -> None:
        match intent_count:
            case int():
                self._emit(RoutingDetail(
                    "fanout", reason="storage",
                    measurements=DiagnosticMeasurements(item_count=intent_count),
                ))
            case None:
                self._emit(RoutingDetail("route", reason="storage"))
            case unreachable:
                assert_never(unreachable)

    def _emit(
        self, detail: RoutingDetail, *, route_id: str | None = None, ordinal: int | None = None,
    ) -> None:
        self._observer.emit(detail, correlation=replace(
            self._correlation,
            route_id=bounded_identifier(route_id) if route_id is not None else None,
            processor_id=(bounded_identifier(f"processor-{ordinal}")
                          if ordinal is not None else None),
        ))
