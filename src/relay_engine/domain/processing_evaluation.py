from dataclasses import dataclass, field

from relay_engine.domain.models import Content, DeliveryIntent
from relay_engine.domain.processing_trace import ProcessingTrace
from relay_engine.domain.routing_errors import RoutingError


@dataclass(frozen=True, slots=True)
class PipelineReturned:
    content: Content | None
    trace: ProcessingTrace | None = None


@dataclass(frozen=True, slots=True)
class PipelineFailed:
    error: RoutingError = field(repr=False)
    trace: ProcessingTrace | None = None


type PipelineEvaluation = PipelineReturned | PipelineFailed


@dataclass(frozen=True, slots=True)
class RoutingReturned:
    intents: tuple[DeliveryIntent, ...]
    trace: ProcessingTrace | None = None


@dataclass(frozen=True, slots=True)
class RoutingFailed:
    error: RoutingError = field(repr=False)
    trace: ProcessingTrace | None = None


type RoutingEvaluation = RoutingReturned | RoutingFailed
