import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.application.delivery import open_delivery
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.client_runtime_fixture import (
    RecordingClient,
    RecordingFactory,
    RecordingSecrets,
    runtime_config,
)


class ConfigurationErrorContextTests(IsolatedAsyncioTestCase):
    async def test_preserves_error_when_startup_destination_validation_fails(self) -> None:
        """Given a config error; When startup fails; Then preserve it and drain resources."""
        factory = RecordingFactory()
        registry = Registry()
        registry.register("clients", "recording", factory)
        failure = ConfigurationError("targets.destination", "validation failed")
        filters = tuple(logging.getLogger("apprise").filters)
        with TemporaryDirectory() as directory:
            database = Path(directory) / "not-created.db"
            with (
                patch.object(RecordingClient, "validate_destination", side_effect=failure),
                self.assertRaises(ConfigurationError) as raised,
            ):
                async with open_delivery(
                    SqliteSettings(database), config=runtime_config(),
                    secrets=RecordingSecrets(), registry=registry,
                ):
                    self.fail("invalid startup reached caller work")
            self.assertIs(raised.exception, failure)
            self.assertFalse(database.exists())
        self.assertEqual(factory.events, ["client:1", "client:0"])
        self.assertEqual(tuple(logging.getLogger("apprise").filters), filters)

    async def test_preserves_error_when_runtime_body_reports_configuration_failure(self) -> None:
        """Given an open scope; When its body raises a config error; Then preserve its identity."""
        factory = RecordingFactory()
        registry = Registry()
        registry.register("clients", "recording", factory)
        failure = ConfigurationError("runtime", "configuration failed")
        with self.assertRaises(ConfigurationError) as raised:
            async with open_client_runtime(
                runtime_config(), secrets=RecordingSecrets(), registry=registry,
            ):
                raise failure

        self.assertIs(raised.exception, failure)
        self.assertEqual(factory.events, ["client:1", "client:0"])
