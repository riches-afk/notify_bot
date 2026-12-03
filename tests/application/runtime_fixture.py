import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from relay_engine.application.config_check import capture_configuration
from relay_engine.application.polling_session import PollingSession
from relay_engine.application.runtime import Runtime
from relay_engine.application.streaming import open_streaming
from relay_engine.contracts.observability import OutcomeObserver
from relay_engine.contracts.polling import PollingReporter
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.streaming import StreamReporter
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.json_log_format import LogLevel
from relay_engine.infrastructure.json_logging import JsonLogWriter, open_json_logger
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.dispatcher_fixture import dispatch_snapshot
from tests.application.polling_fixture import PollingFixture


class RuntimeFixture(PollingFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        config = self.parsed.config.model_copy(update={
            "storage": self.parsed.config.storage.model_copy(update={
                "sqlite_path": str(self.path), "busy_timeout_ms": 1234,
            }),
        })
        self.parsed = replace(self.parsed, config=config, snapshot=dispatch_snapshot(config))
        self.config_path = self.path.with_suffix(".yaml")
        self.config_path.write_text(config.model_dump_json(), encoding="utf-8")
        self.log = StringIO()
        self.entered = asyncio.Event()
        self.entry_release = asyncio.Event()
        self.entry_release.set()
        self.session: PollingSession | None = None
        self.received: ParsedConfiguration | None = None
        self.received_settings: SqliteSettings | None = None
        self.check = self.enterContext(patch(
            "relay_engine.application.runtime.capture_configuration",
            side_effect=capture_configuration,
        ))

        def normalize(
            text: str, registry: Registry, environment: Mapping[str, str] | None = None,
        ) -> ParsedConfiguration:
            return self.parsed

        self.enterContext(patch(
            "relay_engine.application.config_check.parse_configuration", side_effect=normalize,
        ))
        self.enterContext(patch(
            "relay_engine.application.runtime_services.open_json_logger",
            side_effect=self.logger,
        ))
        self.runtime = Runtime(self.config_path, session_factory=self.factory)

    @asynccontextmanager
    async def logger(
        self, level: LogLevel, *, log_file: str | None = None, database: Path | None = None,
    ) -> AsyncIterator[JsonLogWriter]:
        async with open_json_logger(level, stream=self.log,
                                    log_file=log_file, database=database) as writer:
            yield writer

    @asynccontextmanager
    async def factory(
        self, settings: SqliteSettings, *, parsed: ParsedConfiguration,
        secrets: SecretProvider, reporter: PollingReporter, stream_reporter: StreamReporter,
        outcomes: OutcomeObserver,
    ) -> AsyncIterator[PollingSession]:
        self.received = parsed
        self.received_settings = settings
        self.entered.set()
        await self.entry_release.wait()
        async with open_streaming(
            settings, parsed=parsed, secrets=secrets, reporter=reporter,
            stream_reporter=stream_reporter, outcomes=outcomes, registry=self.registry,
            scheduler_factory=self.scheduler.factory,
        ) as session:
            self.session = session
            yield session

    async def start_runtime(self) -> asyncio.Task[None]:
        task = asyncio.create_task(self.runtime.run())
        await asyncio.wait_for(self.scheduler.started.wait(), 5)
        return task
