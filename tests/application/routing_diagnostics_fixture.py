from relay_engine.application.diagnostics import BufferedDiagnostics
from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.application.routing_worker import RoutingWorker
from relay_engine.contracts.routing import CompiledRoutingConfig
from relay_engine.domain.models import DeliveryIntent, InboundMessage
from relay_engine.domain.processing_evaluation import RoutingEvaluation
from relay_engine.processing.router import PureRouter
from tests.application.routing_sqlite_fixture import RoutingSqliteFixture


class EvaluationClock:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> float:
        current = self.calls / 8
        self.calls += 1
        return current


class LegacyDispatchProbe(PureRouter):
    def __init__(self) -> None:
        self.calls = 0

    async def route(
        self, message: InboundMessage, routing_config: CompiledRoutingConfig,
    ) -> tuple[DeliveryIntent, ...]:
        self.calls += 1
        return await PureRouter().route(message, routing_config)

    async def evaluate(
        self, message: InboundMessage, routing_config: CompiledRoutingConfig,
        *, trace_limit: int = 0,
    ) -> RoutingEvaluation:
        raise AssertionError("worker selected diagnostic evaluation while disabled")


class RoutingDiagnosticsFixture(RoutingSqliteFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.diagnostics = BufferedDiagnostics("routing_run", clock=lambda: 1234)
        self.monotonic = EvaluationClock()
        self.worker = RoutingWorker(
            self.repository, RoutingCompiler(self.registry), clock=lambda: self.now,
            diagnostics=self.diagnostics, monotonic=self.monotonic,
        )
