import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

from relay_engine.application.diagnostics import BufferedDiagnostics, NullDiagnostics
from relay_engine.application.lifecycle_diagnostics import LifecycleDiagnostics
from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.application.polling_session import PollingSession
from relay_engine.application.runtime_maintenance import maintain
from relay_engine.application.runtime_monitoring import RuntimeMonitor
from relay_engine.application.runtime_support import RuntimeSettings, SessionFactory
from relay_engine.application.runtime_tasks import RuntimeTasks
from relay_engine.contracts.llm_debug import LlmDebugSink
from relay_engine.contracts.observability import RuntimePublisher
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import FileIdentity, RuntimePhase
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.json_logging import open_json_logger
from relay_engine.infrastructure.runtime_identity import database_identity
from relay_engine.infrastructure.sqlite_connection import SqliteSettings

if TYPE_CHECKING:
    from relay_engine.infrastructure.json_logging import JsonLogWriter


class RuntimeServices:
    def __init__(
        self, parsed: ParsedConfiguration, settings: SqliteSettings, *,
        publisher: RuntimePublisher, tasks: RuntimeTasks, stopped: asyncio.Event,
        timing: RuntimeSettings,
    ) -> None:
        self.parsed = parsed
        self.settings = settings
        self.tasks = tasks
        self.stopped = stopped
        self.timing = timing
        self.diagnostics = (
            BufferedDiagnostics(publisher.run_id, clock=timing.clock)
            if parsed.config.engine.log_level == "DEBUG" else NullDiagnostics()
        )
        self.lifecycle = LifecycleDiagnostics(self.diagnostics, clock=timing.monotonic)
        self._drain_started: float | None = None
        self.telemetry = InMemoryTelemetry(
            tuple(source.id for source in parsed.config.sources if source.enabled),
            clock=timing.clock,
        )
        self.monitor = RuntimeMonitor(
            publisher, self.telemetry, settings=settings, config_hash=parsed.snapshot.config_hash,
            timing=timing, tasks=tasks, diagnostics=self.diagnostics,
        )
        self.session: PollingSession | None = None

    def stop(self) -> None:
        first = not self.monitor.stopping
        if first:
            self._drain_started = self.lifecycle.begin(
                "stopping", reason="fatal" if self.tasks.error is not None else "shutdown",
            )
        self.stopped.set()
        self.monitor.stop()
        if self.session is not None:
            self.session.stop()
            if first:
                self.lifecycle.mark(
                    "admission_closed",
                    reason="fatal" if self.tasks.error is not None else "shutdown",
                )

    async def _invoke(self, session: PollingSession, started: asyncio.Event) -> None:
        completed = False
        try:
            started.set()
            if not self.stopped.is_set():
                await session.run()
                if not self.stopped.is_set():
                    raise ValueConstraintError("runtime pipeline exited before stop")
            completed = True
        finally:
            self.tasks.capture(completed)

    async def run(
        self, factory: SessionFactory, secrets: SecretProvider, *,
        bind_logger: Callable[[LlmDebugSink], SessionFactory] | None = None,
    ) -> None:
        if self.stopped.is_set():
            return
        resources = AsyncExitStack()
        writer: JsonLogWriter | None = None
        completed = False
        try:
            writer = await resources.enter_async_context(open_json_logger(
                self.parsed.config.engine.log_level,
                log_file=self.parsed.config.engine.log_file, database=self.settings.database,
            ))
            selected = factory if bind_logger is None else bind_logger(writer)
            self.lifecycle.mark("beginning", outcome="started")
            self.lifecycle.mark("configuration")
            if await asyncio.to_thread(self.settings.database.exists):
                self.monitor.database = await database_identity(self.settings.database)
                initial: RuntimePhase = "stopping" if self.stopped.is_set() else "starting"
                await self.monitor.publish(initial, self.monitor.database, writer)
            if not self.stopped.is_set():
                await self._pipeline(selected, secrets, writer)
            completed = True
        finally:
            self.tasks.capture(completed)
            self.stop()
            if writer is not None:
                self.lifecycle.mark(
                    "drained", outcome="succeeded" if self.tasks.error is None else "failed",
                    reason="fatal" if self.tasks.error is not None else None,
                    since=self._drain_started,
                )
                await self.tasks.finish(self.monitor.flush_diagnostics(writer))
            await self.tasks.finish(resources.aclose())
            await self.tasks.finish(self.monitor.finalize())

    async def _pipeline(
        self, factory: SessionFactory, secrets: SecretProvider,
        writer: "JsonLogWriter",
    ) -> None:
        resources = AsyncExitStack()
        monitoring: asyncio.Task[None] | None = None
        maintenance: asyncio.Task[None] | None = None
        database: FileIdentity | None = None
        completed = False
        try:
            entry_started = self.lifecycle.begin("session")
            entered = False
            try:
                session = await resources.enter_async_context(factory(
                    self.settings, parsed=self.parsed, secrets=secrets, reporter=self.telemetry,
                    stream_reporter=self.telemetry, outcomes=self.telemetry,
                ))
                entered = True
            finally:
                self.tasks.capture(entered)
                self.lifecycle.mark(
                    "session", outcome=("succeeded" if entered else
                                        "failed" if self.tasks.error is not None else "cancelled"),
                    reason="fatal" if not entered and self.tasks.error is not None else None,
                    since=entry_started,
                )
            self.lifecycle.mark("preflight")
            self.session = session
            self.tasks.session = session
            database = await database_identity(self.settings.database)
            if self.monitor.database is None:
                self.monitor.database = database
                initial: RuntimePhase = "stopping" if self.stopped.is_set() else "starting"
                await self.monitor.publish(initial, database, writer)
            running: asyncio.Task[None] | None = None
            if not self.stopped.is_set():
                started = asyncio.Event()
                running = self.tasks.start(self._invoke(session, started))
                await started.wait()
            monitoring = self.tasks.start(self.monitor.run(session, database, writer))
            if running is not None:
                maintenance = self.tasks.start(maintain(
                    self.settings, self.stopped,
                    retention_days=self.parsed.config.storage.retention_days, timing=self.timing,
                    tasks=self.tasks, diagnostics=self.diagnostics,
                ))
                await self.tasks.drain(running)
            completed = True
        finally:
            self.tasks.capture(completed)
            self.stop()
            if maintenance is not None:
                await self.tasks.drain(maintenance)
            await self.tasks.finish(self._cleanup(resources))
            self.monitor.closed.set()
            self.monitor.wake.set()
            if monitoring is not None:
                await self.tasks.drain(monitoring)
            if database is not None:
                phase: RuntimePhase = "stopped" if self.tasks.error is None else "failed"
                await self.tasks.finish(self.monitor.publish(phase, database, writer))

    async def _cleanup(self, resources: AsyncExitStack) -> None:
        started = self.lifecycle.begin("cleanup")
        completed = False
        try:
            await resources.aclose()
            completed = True
        finally:
            self.tasks.capture(completed)
            self.lifecycle.mark(
                "cleanup", outcome=("succeeded" if completed else
                                    "failed" if self.tasks.error is not None else "cancelled"),
                reason="fatal" if not completed and self.tasks.error is not None else None,
                since=started,
            )
