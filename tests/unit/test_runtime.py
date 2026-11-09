from pathlib import Path
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.runtime import Runtime
from relay_engine.domain.errors import ConfigurationError


class RuntimeTests(IsolatedAsyncioTestCase):
    async def test_rejects_missing_configuration_when_runtime_runs(self) -> None:
        """Given a missing configuration; When run; Then reject instead of running a scaffold."""
        runtime = Runtime(Path("missing-runtime-configuration.yaml"))

        with self.assertRaises(ConfigurationError):
            await runtime.run()
