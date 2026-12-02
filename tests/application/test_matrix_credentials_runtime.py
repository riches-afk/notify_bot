import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from unittest.mock import patch

from relay_engine.application.polling_session import PollingSession
from relay_engine.application.runtime import Runtime
from relay_engine.application.streaming import open_streaming
from relay_engine.contracts.observability import OutcomeObserver
from relay_engine.contracts.polling import PollingReporter
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.streaming import StreamReporter
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config import ParsedConfiguration, parse_configuration
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.matrix_credentials_fixture import MatrixCredentialsFixture


class MatrixCredentialsRuntimeTests(MatrixCredentialsFixture):
    def setUp(self) -> None:
        super().setUp()
        self.raw_file(self.payload("ready"))
        self.crypto.mkdir(mode=0o700, parents=True)
        self.crypto.parent.chmod(0o700)
        (self.crypto / "crypto.db").touch(mode=0o600)
        self.write_config()

    @asynccontextmanager
    async def factory(
        self, settings: SqliteSettings, *, parsed: ParsedConfiguration,
        secrets: SecretProvider, reporter: PollingReporter, stream_reporter: StreamReporter,
        outcomes: OutcomeObserver,
    ) -> AsyncIterator[PollingSession]:
        self.received = parsed
        self.values = {name: secrets.get(name) for name in self.environment}
        async with open_streaming(
            settings, parsed=parsed, secrets=secrets, reporter=reporter,
            stream_reporter=stream_reporter, outcomes=outcomes,
            scheduler_factory=self.scheduler.factory,
        ) as session:
            yield session

    async def test_consumes_ready_once_when_default_runtime_has_no_matrix_environment(self) -> None:
        # Given
        expected = parse_configuration(self.config.model_dump_json(), builtin_registry(),
                                       self.environment)
        before = self.path.read_bytes()
        # When
        with (
            patch.dict(os.environ, self.environment, clear=True),
            patch("relay_engine.application.streaming.ApsPollingScheduler",
                  return_value=self.scheduler),
            patch("relay_engine.application.matrix_credentials.read_matrix_credentials",
                  wraps=read_matrix_credentials) as reader,
        ):
            await self.drive(Runtime(self.config_path))
            self.assertEqual(dict(os.environ), self.environment)
        # Then
        reader.assert_called_once_with(self.path)
        with closing(sqlite3.connect(self.root / "inbox.db")) as connection:
            rows = connection.execute(
                "SELECT config_hash, rules_json FROM routing_snapshots",
            ).fetchall()
        self.assertEqual(rows, [(expected.snapshot.config_hash, expected.snapshot.rules_json)])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn("crypto_store_path", expected.config.clients[0].options)
        for value in self.expected.values():
            self.assertNotIn(value, expected.snapshot.rules_json)

    async def test_preserves_injected_port_when_matrix_credentials_are_private(self) -> None:
        # Given
        ambient = {**self.environment, **dict.fromkeys(self.expected, "ambient-value")}
        # When
        with patch.dict(os.environ, ambient, clear=True):
            await self.drive(Runtime(self.config_path, session_factory=self.factory))
        # Then
        self.assertEqual(self.values, self.environment)
        assert self.received is not None
        self.assertNotIn("crypto_store_path", self.received.config.clients[0].options)

    async def test_rejects_before_inbox_when_only_ambient_matrix_credentials_exist(self) -> None:
        # Given
        self.path.unlink()
        # When / Then
        with (patch.dict(os.environ, {**self.environment, **self.expected}, clear=True),
              self.assertRaises(ConfigurationError) as raised):
            await Runtime(self.config_path).run()
        self.assertEqual(raised.exception.path, "matrix_credentials")
        self.assertFalse((self.root / "inbox.db").exists())
