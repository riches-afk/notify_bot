import asyncio

from relay_engine.application.diagnostics import BufferedDiagnostics, NullDiagnostics
from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.application.polling_session import PollingSession
from relay_engine.application.runtime_support import RuntimeSettings
from relay_engine.application.runtime_tasks import RuntimeTasks
from relay_engine.contracts.observability import RuntimePublisher
from relay_engine.domain.diagnostics import (
    MAX_DIAGNOSTIC_COUNT,
    DiagnosticMeasurements,
    LifecycleDetail,
    MaintenanceDetail,
)
from relay_engine.domain.runtime_status import FileIdentity, RuntimePhase, RuntimeSnapshot
from relay_engine.infrastructure.json_logging import JsonLogWriter
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_operations import open_operations_reader


class RuntimeMonitor:
    def __init__(
        self, publisher: RuntimePublisher, telemetry: InMemoryTelemetry, *,
        settings: SqliteSettings, config_hash: str, timing: RuntimeSettings, tasks: RuntimeTasks,
        diagnostics: BufferedDiagnostics | NullDiagnostics | None = None,
    ) -> None:
        self.publisher = publisher
        self.telemetry = telemetry
        self.settings = settings
        self.config_hash = config_hash
        self.timing = timing
        self.tasks = tasks
        self.diagnostics = NullDiagnostics() if diagnostics is None else diagnostics
        self.wake = asyncio.Event()
        self.closed = asyncio.Event()
        self.stopping = False
        self._phase: RuntimePhase | None = None
        self.database: FileIdentity | None = None

    def stop(self) -> None:
        if not self.stopping:
            self.stopping = True
            self.wake.set()

    async def _snapshot(self, phase: RuntimePhase, database: FileIdentity) -> int:
        now = self.timing.clock()
        snapshot = RuntimeSnapshot(
            1, self.publisher.run_id, self.publisher.identity, database, self.config_hash,
            phase, now, self.timing.boottime(), self.telemetry.sample(now),
        )
        await self.publisher.publish(snapshot)
        return now

    async def finalize(self) -> None:
        if self.database is not None:
            phase: RuntimePhase = "stopped" if self.tasks.error is None else "failed"
            await self._snapshot(phase, self.database)

    async def publish(
        self, phase: RuntimePhase, database: FileIdentity, writer: JsonLogWriter,
    ) -> None:
        now = await self._snapshot(phase, database)
        transition = phase if self._phase != phase else None
        self._phase = phase
        if transition == "running" and self.diagnostics.enabled:
            self.diagnostics.emit(LifecycleDetail("running"))
        await self.flush_diagnostics(writer)
        await writer.publish(self.telemetry.drain_records(), timestamp_ms=now, phase=transition)

    async def flush_diagnostics(self, writer: JsonLogWriter) -> None:
        if self.diagnostics.enabled:
            records = self.diagnostics.drain_records()
            if records:
                await writer.publish_diagnostics(records)

    async def run(
        self, session: PollingSession, database: FileIdentity, writer: JsonLogWriter,
    ) -> None:
        next_metrics = self.timing.monotonic() + self.timing.metrics_seconds
        while not self.closed.is_set():
            self.wake.clear()
            observation = session.observation
            if observation.error is not None:
                self.tasks.fail(observation.error)
            phase = observation.phase
            if self.tasks.error is not None:
                phase = "failed"
            elif self.stopping or phase == "stopped":
                phase = "stopping"
            await self.publish(phase, database, writer)
            if not self.stopping and self.timing.monotonic() >= next_metrics:
                await self.metrics(writer)
                next_metrics = self.timing.monotonic() + self.timing.metrics_seconds
            if not self.closed.is_set():
                await self.timing.wait(self.wake, self.timing.heartbeat_seconds)

    async def metrics(self, writer: JsonLogWriter) -> None:
        now = self.timing.clock()
        started = self.timing.monotonic() if self.diagnostics.enabled else None
        async with open_operations_reader(self.settings) as reader:
            completed = False
            try:
                sample = await reader.sample(now)
                completed = True
            finally:
                self.tasks.capture(completed)
        if self.diagnostics.enabled and started is not None:
            self.diagnostics.emit(MaintenanceDetail(
                "metrics", measurements=DiagnosticMeasurements(
                    duration_ms=max(0, int((self.timing.monotonic() - started) * 1000)),
                ),
            ))
        gauges: tuple[tuple[str, int], ...] = (
            ("inbound_pending", sample.pending_events),
            ("delivery_backlog", sample.pending_deliveries + sample.retry_deliveries
             + sample.sending_deliveries),
        )
        oldest = sample.oldest_pending_at_ms
        if oldest is not None and oldest <= now:
            gauges += (("inbound_oldest_pending_seconds", (now - oldest) // 1000),)
        await writer.publish((), timestamp_ms=now, metrics=(
            *self.telemetry.metric_counts(), *gauges, ("logging_failures_total", writer.failures),
            ("diagnostic_records_dropped_total", min(
                MAX_DIAGNOSTIC_COUNT, self.diagnostics.dropped + writer.diagnostics_dropped,
            )),
        ))
