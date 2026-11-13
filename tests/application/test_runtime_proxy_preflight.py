from dataclasses import replace
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.runtime import Runtime
from relay_engine.application.runtime_support import streaming_session
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config_schema import ClientConfig
from tests.application.source_runtime_fixture import source_configuration
from tests.application.test_network_runtime import proxy_configuration


class RuntimeProxyPreflightTests(IsolatedAsyncioTestCase):
    async def test_rejects_factory_when_even_default_session_is_explicitly_supplied(self) -> None:
        """Given explicit factory injection; When proxy Runtime runs; Then reject before owner."""
        parsed = proxy_configuration(source_configuration([]))
        runtime = Runtime(Path("unused.yaml"), session_factory=streaming_session)
        with (patch("relay_engine.application.runtime.check_configuration", return_value=parsed),
              patch("relay_engine.infrastructure.runtime_sidecar.open_runtime_owner",
                    side_effect=AssertionError("owner before proxy preflight")),
              self.assertRaises(ConfigurationError) as raised):
            await runtime.run()
        self.assertEqual(raised.exception.path, "network.proxy")

    async def test_rejects_unused_apprise_when_runtime_would_acquire_owner(self) -> None:
        """Given enabled Apprise without routes; When running; Then fail before owner/services."""
        parsed = proxy_configuration(source_configuration([]))
        parsed = replace(parsed, config=parsed.config.model_copy(update={
            "clients": (ClientConfig(id="unused", plugin="apprise"),),
        }))
        with (patch("relay_engine.application.runtime.check_configuration", return_value=parsed),
              patch("relay_engine.infrastructure.runtime_sidecar.open_runtime_owner",
                    side_effect=AssertionError("owner before binding validation")),
              patch("relay_engine.application.runtime_services.RuntimeServices",
                    side_effect=AssertionError("services before binding validation")),
              self.assertRaises(ConfigurationError) as raised):
            await Runtime(Path("unused.yaml")).run()
        self.assertEqual(raised.exception.path, "clients.0.plugin")

    async def test_rejects_missing_credentials_when_runtime_would_acquire_owner(self) -> None:
        """Given unavailable proxy credentials; When running; Then fail before ownership/DB."""
        parsed = proxy_configuration(source_configuration([]), authenticated=True)
        with (patch("relay_engine.application.runtime.check_configuration", return_value=parsed),
              patch.dict("os.environ", {}, clear=True),
              patch("relay_engine.infrastructure.runtime_sidecar.open_runtime_owner",
                    side_effect=AssertionError("owner before credential resolution")),
              self.assertRaises(ConfigurationError) as raised):
            await Runtime(Path("unused.yaml")).run()
        self.assertTrue(raised.exception.path.startswith("network.proxy"))
