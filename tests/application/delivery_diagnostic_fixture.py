from dataclasses import replace

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.application.client_runtime import ClientRuntime
from relay_engine.application.delivery_binding import DeliveryBindings
from relay_engine.application.delivery_dispatcher import DeliveryDispatcher
from relay_engine.application.diagnostics import BufferedDiagnostics
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.diagnostics import DeliveryDetail, DiagnosticRecord
from tests.application.dispatcher_fixture import DispatcherFixture
from tests.application.test_dispatcher_physical import PhysicalClient


class DeliveryDiagnosticFixture(DispatcherFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.diagnostics = BufferedDiagnostics("delivery_run", clock=lambda: self.now)

    def traced(
        self, repository: DeliveryRepository, runtime: ClientRuntime,
    ) -> DeliveryDispatcher:
        dispatcher = DeliveryDispatcher(
            repository, runtime, clock=lambda: self.now, monotonic=lambda: self.monotime,
            diagnostics=self.diagnostics,
        )
        self.stack.push_async_callback(dispatcher.aclose)
        return dispatcher

    def records(self, stage: str) -> tuple[DiagnosticRecord, ...]:
        return tuple(record for record in self.diagnostics.drain_records()
                     if isinstance(record.detail, DeliveryDetail) and record.detail.stage == stage)

    async def physical(self) -> tuple[DeliveryRepository, ClientRuntime, PhysicalClient]:
        await self.seed()
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now + 1_000_000_000} "
                 "WHERE target_id='second'")
        repository, runtime = await self.resources()
        runner = ExecutorBlockingSendRunner(runtime.settings.global_concurrency)
        self.stack.push_async_callback(runner.aclose)
        client = PhysicalClient(runner)
        self.addCleanup(client.release.set)
        self.stack.push_async_callback(client.aclose)
        clients = {**runtime.clients, "alpha": client}
        runtime = replace(runtime, clients=clients,
                          bindings=DeliveryBindings(self.config, clients, self.registry))
        return repository, runtime, client
