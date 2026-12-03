from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.runtime import Runtime
from relay_engine.application.runtime_support import streaming_session
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config_schema import ClientConfig, RelayConfig
from tests.application.source_runtime_fixture import source_configuration
from tests.application.test_network_runtime import proxy_configuration


class RuntimeProxyPreflightTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="runtime-proxy-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.config_path = self.directory / "relay.yaml"
        self.database = self.directory / "inbox.db"

    def write_config(self, config: RelayConfig) -> None:
        configured = config.model_copy(update={"storage": config.storage.model_copy(update={
            "sqlite_path": str(self.database),
        })})
        self.config_path.write_text(configured.model_dump_json(), encoding="utf-8")

    async def test_rejects_factory_when_default_session_is_explicitly_supplied(self) -> None:
        # Given
        self.write_config(proxy_configuration(source_configuration([])).config)
        # When / Then
        with (patch("relay_engine.application.runtime_services.RuntimeServices",
                    side_effect=AssertionError("services before proxy preflight")),
              self.assertRaises(ConfigurationError) as raised):
            await Runtime(self.config_path, session_factory=streaming_session).run()
        self.assertEqual(raised.exception.path, "network.proxy")
        self.assertFalse(self.database.exists())
        self.assertTrue((self.directory / ".inbox.db.runtime" / "owner.lock").is_file())

    async def test_rejects_unused_apprise_when_runtime_has_reserved_inbox(self) -> None:
        # Given
        config = proxy_configuration(source_configuration([])).config
        self.write_config(config.model_copy(update={
            "clients": (ClientConfig(id="unused", plugin="apprise"),),
        }))
        # When / Then
        with (patch("relay_engine.application.runtime_services.RuntimeServices",
                    side_effect=AssertionError("services before binding validation")),
              self.assertRaises(ConfigurationError) as raised):
            await Runtime(self.config_path).run()
        self.assertEqual(raised.exception.path, "clients.0.plugin")
        self.assertFalse(self.database.exists())
        self.assertTrue((self.directory / ".inbox.db.runtime" / "owner.lock").is_file())

    async def test_rejects_missing_proxy_credentials_when_runtime_has_reserved_inbox(self) -> None:
        # Given
        self.write_config(proxy_configuration(source_configuration([]), authenticated=True).config)
        # When / Then
        with (patch.dict("os.environ", {}, clear=True),
              self.assertRaises(ConfigurationError) as raised):
            await Runtime(self.config_path).run()
        self.assertTrue(raised.exception.path.startswith("network.proxy"))
        self.assertFalse(self.database.exists())
        self.assertTrue((self.directory / ".inbox.db.runtime" / "owner.lock").is_file())
