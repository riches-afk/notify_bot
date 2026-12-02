import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.application.polling_session import PollingSession
from relay_engine.application.runtime import Runtime
from relay_engine.application.streaming import open_streaming
from relay_engine.contracts.observability import OutcomeObserver
from relay_engine.contracts.polling import PollingReporter
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.streaming import StreamReporter
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import MatrixStorageLayout
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config import ParsedConfiguration
from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    MatrixConfig,
    RelayConfig,
    StorageConfig,
    TargetConfig,
)
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.polling_fixture import GatedScheduler
from tests.infrastructure.matrix_onboarding_fixture import MatrixOnboardingFixture
from tests.unit.matrix_config_fixture import MATRIX_ENVIRONMENT, matrix_text


class MatrixCredentialsFixture(MatrixOnboardingFixture, IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory(prefix="matrix-credentials-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.base = self.root / "managed"
        self.base.mkdir(mode=0o700)
        with open_matrix_root(MatrixStorageLayout(self.base)) as root:
            root.check()
        self.path = self.base / "credential" / "18446744073709551615.json"
        self.crypto = self.base / "crypto" / "18446744073709551615"
        self.lock = self.path.with_name(f".{self.path.name}.onboarding.lock")
        self.config_path = self.root / "relay.json"
        self.options = MatrixOptions(
            homeserver_env="OVERLAY_SERVER", user_id_env="OVERLAY_USER",
            device_id_env="OVERLAY_DEVICE", access_token_env="OVERLAY_TOKEN",
            pickle_key_env="OVERLAY_PICKLE", crypto_store_path=str(self.crypto),
        )
        self.config = RelayConfig(
            schema_version=1, storage=StorageConfig(sqlite_path=str(self.root / "inbox.db")),
            matrix=MatrixConfig(base_path=str(self.base)),
            clients=(ClientConfig(id="18446744073709551615", plugin="matrix_e2ee",
                                  options=self.options.model_dump(
                                      mode="json", exclude={"crypto_store_path"},
                                  )),),
            targets=(
                 TargetConfig(id="other-target", client_id="18446744073709551615",
                              destination={"url_env": "OVERLAY_ROOM"}),
                TargetConfig(id="matrix-target", client_id="18446744073709551615",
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

    def payload(self, stage: str = "login_pending", **updates: JsonValue) -> bytes:
        return super().payload(stage, **{"client_id": "18446744073709551615", **updates})

    def write_config(self) -> None:
        if self.crypto.is_dir():
            (self.crypto / "owner.lock").touch(mode=0o600)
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


class ManagedMatrixCredentialsFixture(TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory(prefix="managed-matrix-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.base = self.root / "managed"
        self.base.mkdir(mode=0o700)
        with open_matrix_root(MatrixStorageLayout(self.base)) as root:
            root.check()
        self.client_id = "18446744073709551615"
        self.path = self.base / "credential" / f"{self.client_id}.json"
        self.crypto = self.base / "crypto" / self.client_id
        self.config_path = self.root / "relay.yaml"
        self.text = matrix_text().replace("matrix: {}", f"matrix: {{base_path: {self.base}}}")
        self.environment = dict(MATRIX_ENVIRONMENT)

    def write_config(self) -> None:
        self.config_path.write_text(self.text, encoding="utf-8")

    def payload(self, **updates: JsonValue) -> bytes:
        values: dict[str, JsonValue] = {
            "schema_version": 1, "phase": "ready", "client_id": self.client_id,
            "target_id": "alerts", "homeserver": "https://matrix.example.org",
            "user_id": "@bot:example.org", "device_id": "ENGINE",
            "access_token": "private-access-token", "pickle_key": "private-pickle-key-" * 3,
            "room_id": "!room:example.org", "crypto_store_path": str(self.crypto),
        }
        values.update(updates)
        return json.dumps(values).encode()

    def ready_files(self, **updates: JsonValue) -> None:
        for directory in (self.path.parent, self.crypto.parent, self.crypto):
            directory.mkdir(mode=0o700, exist_ok=True)
        self.path.write_bytes(self.payload(**updates))
        self.path.chmod(0o600)
        self.path.with_name(f".{self.path.name}.onboarding.lock").touch(mode=0o600)
        (self.crypto / "crypto.db").touch(mode=0o600)
        (self.crypto / "owner.lock").touch(mode=0o600)
