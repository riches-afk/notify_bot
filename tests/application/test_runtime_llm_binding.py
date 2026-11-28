import asyncio
import os
from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.matrix_credentials import matrix_credentials_context
from relay_engine.application.runtime import Runtime
from relay_engine.infrastructure.config import _snapshot
from tests.application.matrix_credentials_fixture import MatrixCredentialsFixture
from tests.application.polymarket_llm_runtime_fixture import LlmContextCapture
from tests.application.runtime_fixture import RuntimeFixture


class RuntimeLlmBindingTests(RuntimeFixture):
    async def test_forwards_path_and_ambient_identity_when_default_session_runs(self) -> None:
        """Given default Runtime; When entering streaming; Then bind its path and environment."""
        config = self.parsed.config.model_copy(update={
            "sources": (), "clients": (), "targets": (), "routes": (),
        })
        self.check.return_value = replace(self.parsed, config=config, snapshot=_snapshot(config))
        capture = LlmContextCapture()
        runtime = Runtime(self.config_path)
        with (patch("relay_engine.application.streaming.open_polymarket_llm", capture),
              patch("relay_engine.application.streaming.ApsPollingScheduler",
                    return_value=self.scheduler)):
            running = asyncio.create_task(runtime.run())
            try:
                await asyncio.wait_for(self.scheduler.started.wait(), 5)
            finally:
                runtime.stop()
                await running
        self.assertEqual(len(capture.calls), 1)
        path, environment = capture.calls[0]
        self.assertEqual(path, self.config_path)
        self.assertIs(environment, os.environ)


class MatrixRuntimeLlmBindingTests(MatrixCredentialsFixture):
    async def test_forwards_overlay_identity_when_default_runtime_uses_credentials(self) -> None:
        """Given a Matrix overlay; When default Runtime composes LLM; Then share its identity."""
        self.persist("ready")
        self.write_config()
        capture = LlmContextCapture()
        with patch.dict(os.environ, self.environment, clear=True):
            context = matrix_credentials_context(self.config_path, self.path)
            with (patch("relay_engine.application.matrix_credentials.matrix_credentials_context",
                        return_value=context),
                  patch("relay_engine.application.streaming.open_polymarket_llm", capture),
                  patch("relay_engine.application.streaming.ApsPollingScheduler",
                        return_value=self.scheduler)):
                await self.drive(Runtime(self.config_path, matrix_credentials=self.path))
        self.assertEqual(len(capture.calls), 1)
        path, environment = capture.calls[0]
        self.assertEqual(path, self.config_path)
        self.assertIs(environment, context.environment)
