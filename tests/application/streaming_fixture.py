from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace

from pydantic import BaseModel

from relay_engine.application.polling_session import PollingSession
from relay_engine.application.streaming import open_streaming
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.plugins import SourcePluginCapabilities
from relay_engine.contracts.source import Source
from relay_engine.domain.streaming import StreamPolicy
from relay_engine.infrastructure.config_schema import SourceConfig, StrictModel
from tests.application.dispatcher_fixture import dispatch_snapshot
from tests.application.polling_fixture import PollingFixture
from tests.application.ws_supervisor_fixture import StreamIterator, StreamReports, StreamSource


class ReplaySource(StreamSource):
    @property
    def streaming_policy(self) -> StreamPolicy:
        return StreamPolicy("checkpoint", 7)


@dataclass(slots=True)
class StreamFactory:
    adapter: Source
    options_schema: type[BaseModel] = StrictModel
    api_version: int = 1
    distribution_version: str = "test"
    capabilities: SourcePluginCapabilities = SourcePluginCapabilities(frozenset({"text"}))
    calls: int = 0
    failure: LookupError | None = None

    def create(self, config: BaseModel) -> Source:
        self.calls += 1
        if self.failure is not None:
            raise self.failure
        return self.adapter


class StreamingFixture(PollingFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.iterator = StreamIterator()
        self.stream = StreamSource(self.iterator)
        self.stream_factory = StreamFactory(self.stream)
        self.registry.register("sources", "stream", self.stream_factory)
        self.stream_reports = StreamReports()
        config = self.parsed.config
        self.configure(config.sources + (SourceConfig(id="live", plugin="stream"),))

    def configure(self, sources: tuple[SourceConfig, ...]) -> None:
        config = self.parsed.config
        config = config.model_copy(update={
            "sources": sources,
            "routes": (config.routes[0].model_copy(update={
                "source_ids": tuple(source.id for source in sources),
            }),),
        })
        self.parsed = replace(self.parsed, config=config, snapshot=dispatch_snapshot(config))

    def scope(
        self, *, diagnostics: DiagnosticObserver | None = None,
    ) -> AbstractAsyncContextManager[PollingSession]:
        return open_streaming(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
            stream_reporter=self.stream_reports, registry=self.registry,
            scheduler_factory=self.scheduler.factory, jitter=lambda: 1.0,
            diagnostics=diagnostics,
        )
