from typing import assert_never

from relay_engine.contracts.processing import Processor
from relay_engine.domain.models import Content, InboundMessage
from relay_engine.domain.processing_evaluation import (
    PipelineEvaluation,
    PipelineFailed,
    PipelineReturned,
)
from relay_engine.domain.processing_trace import ProcessorDecision
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.processing._trace import TraceBuffer


async def run_pipeline(
    message: InboundMessage, processors: tuple[Processor, ...]
) -> Content | None:
    match await evaluate_pipeline(message, processors):
        case PipelineReturned(content=content):
            return content
        case PipelineFailed(error=error):
            raise error
        case unreachable:
            assert_never(unreachable)


async def evaluate_pipeline(
    message: InboundMessage, processors: tuple[Processor, ...], *, trace_limit: int = 0,
) -> PipelineEvaluation:
    trace = TraceBuffer(trace_limit) if trace_limit > 0 else None
    try:
        content = await _run_pipeline(message, processors, trace)
    except RoutingError as error:
        return PipelineFailed(error, trace.snapshot() if trace is not None else None)
    return PipelineReturned(content, trace.snapshot() if trace is not None else None)


async def _run_pipeline(
    message: InboundMessage, processors: tuple[Processor, ...], trace: TraceBuffer | None,
) -> Content | None:
    pristine = message.model_copy(deep=True)
    current = pristine.content
    ordinal = 0
    for processor in processors:
        if trace is not None:
            ordinal += 1
        view = InboundMessage(
            schema_version=pristine.schema_version,
            id=pristine.id,
            source_id=pristine.source_id,
            dedup_key=pristine.dedup_key,
            occurred_at=pristine.occurred_at,
            received_at=pristine.received_at,
            content=current.model_copy(deep=True),
            attributes=pristine.attributes,
            route_config_hash=pristine.route_config_hash,
        )
        try:
            processed = await processor.process(view)
        except RoutingError as error:
            if trace is not None and trace.reserve():
                trace.decisions.append(ProcessorDecision(
                    ordinal, "error", current.kind, route_id=trace.route_id, error_code=error.code,
                ))
            raise
        if processed is None:
            if trace is not None and trace.reserve():
                trace.decisions.append(ProcessorDecision(
                    ordinal, "drop", current.kind, route_id=trace.route_id,
                ))
            return None
        if trace is not None and trace.reserve():
            trace.decisions.append(ProcessorDecision(
                ordinal, "keep", current.kind, processed.kind, route_id=trace.route_id,
            ))
        current = processed.model_copy(deep=True)
    return current
