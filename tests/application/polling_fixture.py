import asyncio
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polling import PollingSession, open_polling
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.scheduler import PollJob
from relay_engine.domain.models import JsonValue, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.polling import SchedulerError, SourceError
from relay_engine.infrastructure.config import ParsedConfiguration, parse_configuration
from relay_engine.infrastructure.config_schema import StrictModel
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.dispatcher_fixture import DispatchFactory, UnusedSecrets, turn


class LocalSource:
    def __init__(self) -> None:
        self.checkpoints: list[JsonValue] = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.cancelled = asyncio.Event()
        self.closed = False
        self.error: SourceError | RuntimeError | TimeoutError | None = None

    async def fetch(self, checkpoint: JsonValue) -> SourceBatch:
        self.checkpoints.append(checkpoint)
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            await self.release.wait()
            raise
        if self.error is not None:
            raise self.error
        return SourceBatch(events=(SourceEvent(
            external_id="stable-item", content=TextContent(text="local message"),
        ),), has_checkpoint=True, checkpoint="next-page")

    async def aclose(self) -> None:
        self.closed = True


@dataclass(slots=True)
class LocalFactory:
    sources: list[LocalSource] = field(default_factory=list)
    api_version: int = 1
    distribution_version: str = "test"
    options_schema: type[StrictModel] = StrictModel
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text"}))

    def create(self, config: StrictModel) -> LocalSource:
        source = LocalSource()
        self.sources.append(source)
        return source


class Reports:
    def __init__(self) -> None:
        self.items: list[PollingReport] = []
        self.queue: asyncio.Queue[PollingReport] = asyncio.Queue()

    def emit(self, report: PollingReport) -> None:
        self.items.append(report)
        self.queue.put_nowait(report)


class GatedScheduler:
    def __init__(self) -> None:
        self.jobs: list[PollJob] = []
        self.started = asyncio.Event()
        self.paused = asyncio.Event()
        self.closed = False
        self.failure = asyncio.Event()
        self.error = SchedulerError("job")
        self.close_calls = 0

    def add(self, job: PollJob) -> None:
        self.jobs.append(job)

    def factory(self) -> "GatedScheduler":
        return self

    def start(self) -> None:
        self.started.set()

    def pause(self) -> None:
        self.paused.set()

    async def wait_failure(self) -> None:
        await self.failure.wait()
        raise self.error

    async def aclose(self) -> None:
        if not self.closed:
            self.close_calls += 1
            self.closed = True


def configuration(registry: Registry) -> ParsedConfiguration:
    return parse_configuration("""
schema_version: 1
sources:
  - id: feed
    plugin: local
    interval_seconds: 1
clients:
  - id: output
    plugin: fake
targets:
  - id: destination
    client_id: output
    destination: {url_env: OUTPUT_URL}
routes:
  - id: forward
    source_ids: [feed]
    target_ids: [destination]
""", registry, {"OUTPUT_URL": "placeholder"})


class PollingFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "polling.db"
        self.settings = SqliteSettings(self.path)
        self.sources = LocalFactory()
        self.clients = DispatchFactory()
        self.registry = Registry()
        self.registry.register("sources", "local", self.sources)
        self.registry.register("clients", "fake", self.clients)
        self.parsed = configuration(self.registry)
        self.scheduler = GatedScheduler()
        self.reports = Reports()
        self.secrets = UnusedSecrets()

    def scope(
        self, *, diagnostics: DiagnosticObserver | None = None,
    ) -> AbstractAsyncContextManager[PollingSession]:
        return open_polling(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
            registry=self.registry, scheduler_factory=self.scheduler.factory,
            diagnostics=diagnostics,
        )

    async def start(self, session: PollingSession) -> asyncio.Task[None]:
        running = asyncio.create_task(session.run())
        await asyncio.wait_for(self.scheduler.started.wait(), 5)
        return running


__all__ = ["PollingFixture", "turn"]
