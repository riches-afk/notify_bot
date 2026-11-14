import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.polling_session import PollingSession
from relay_engine.application.runtime import Runtime
from relay_engine.application.streaming import open_streaming
from relay_engine.contracts.observability import OutcomeObserver
from relay_engine.contracts.polling import PollingReporter
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.streaming import StreamReporter
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    RelayConfig,
    StorageConfig,
    TargetConfig,
)
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.polling_fixture import GatedScheduler
from tests.infrastructure.matrix_onboarding_fixture import MatrixOnboardingFixture


class MatrixCredentialsFixture(MatrixOnboardingFixture, IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.config_path = self.root / "relay.json"
        self.options = MatrixOptions(
            homeserver_env="OVERLAY_SERVER", user_id_env="OVERLAY_USER",
            device_id_env="OVERLAY_DEVICE", access_token_env="OVERLAY_TOKEN",
            pickle_key_env="OVERLAY_PICKLE", crypto_store_path=str(self.crypto),
        )
        self.config = RelayConfig(
            schema_version=1, storage=StorageConfig(sqlite_path=str(self.root / "inbox.db")),
            clients=(ClientConfig(id="matrix-client", plugin="matrix_e2ee",
                                  options=self.options.model_dump(mode="json")),),
            targets=(
                TargetConfig(id="other-target", client_id="matrix-client",
                             destination={"url_env": "OTHER_ROOM"}),
                TargetConfig(id="matrix-target", client_id="matrix-client",
                             destination={"url_env": "OVERLAY_ROOM"}),
            ),
        )
        self.environment = {"OTHER_ROOM": "!other:example.org", "UNRELATED": "retained-value"}
        self.expected = {
            "OVERLAY_SERVER": "https://matrix.example.org", "OVERLAY_USER": "@bot:example.org",
            "OVERLAY_DEVICE": "ENGINE", "OVERLAY_TOKEN": "private-access-token",
            "OVERLAY_PICKLE": "private-pickle-key-" * 3, "OVERLAY_ROOM": "!room:example.org",
        }
        self.scheduler = GatedScheduler()
        self.received: ParsedConfiguration | None = None
        self.connection: MatrixConnection | None = None
        self.values: dict[str, str] = {}

    def write_config(self) -> None:
        self.config_path.write_text(self.config.model_dump_json(), encoding="utf-8")

    @asynccontextmanager
    async def factory(
        self, settings: SqliteSettings, *, parsed: ParsedConfiguration,
        secrets: SecretProvider, reporter: PollingReporter, stream_reporter: StreamReporter,
        outcomes: OutcomeObserver,
    ) -> AsyncIterator[PollingSession]:
        self.received = parsed
        self.values = {name: secrets.get(name) for name in (*self.expected, *self.environment)}
        self.connection = MatrixConnection(
            self.values["OVERLAY_SERVER"], self.values["OVERLAY_USER"],
            self.values["OVERLAY_DEVICE"], self.values["OVERLAY_TOKEN"],
            self.values["OVERLAY_PICKLE"],
        )
        async with open_streaming(
            settings, parsed=parsed, secrets=secrets, reporter=reporter,
            stream_reporter=stream_reporter, outcomes=outcomes,
            scheduler_factory=self.scheduler.factory,
        ) as session:
            yield session

    async def drive(self, runtime: Runtime) -> None:
        running = asyncio.create_task(runtime.run())
        started = asyncio.create_task(self.scheduler.started.wait())
        try:
            async with asyncio.timeout(10):
                await asyncio.wait((running, started), return_when=asyncio.FIRST_COMPLETED)
                if running.done():
                    running.result()
                await started
        finally:
            runtime.stop()
            started.cancel()
            await asyncio.gather(started, return_exceptions=True)
            await running
            await runtime.aclose()

    def ambient(self) -> dict[str, str]:
        return {**os.environ, **self.environment}
