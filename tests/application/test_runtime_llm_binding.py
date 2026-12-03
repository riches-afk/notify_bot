import asyncio
import os
from unittest.mock import patch

from relay_engine.application.runtime import Runtime
from tests.application.matrix_registry_wiring_fixture import MatrixRegistryWiringFixture
from tests.application.polling_fixture import GatedScheduler
from tests.application.polymarket_llm_runtime_fixture import LlmContextCapture


class RuntimeLlmBindingTests(MatrixRegistryWiringFixture):
    async def test_forwards_path_and_ambient_identity_when_default_session_runs(self) -> None:
        """Given default Runtime; When entering streaming; Then bind its path and environment."""
        config = self.parsed.config.model_copy(update={
            "sources": (), "clients": (), "targets": (), "routes": (),
        })
        self.config = config
        self.write_config()
        scheduler = GatedScheduler()
        capture = LlmContextCapture()
        runtime = Runtime(self.config_path)
        with (patch("relay_engine.application.streaming.open_polymarket_llm", capture),
              patch("relay_engine.application.streaming.ApsPollingScheduler",
                    return_value=scheduler)):
            running = asyncio.create_task(runtime.run())
            try:
                await asyncio.wait_for(scheduler.started.wait(), 5)
            finally:
                runtime.stop()
                await running
        self.assertEqual(len(capture.calls), 1)
        path, environment = capture.calls[0]
        self.assertEqual(path, self.config_path)
        self.assertIs(environment, os.environ)


class MatrixRuntimeLlmBindingTests(MatrixRegistryWiringFixture):
    async def test_keeps_matrix_secrets_private_when_default_runtime_composes_llm(self) -> None:
        """Given managed Matrix; When LLM composes; Then receive only the ambient environment."""
        self.write_config()
        capture = LlmContextCapture()
        scheduler = GatedScheduler()
        with (patch.dict(os.environ, {"UNRELATED": "ambient"}, clear=True),
              patch("relay_engine.application.streaming.open_polymarket_llm", capture),
              patch("relay_engine.application.streaming.ApsPollingScheduler",
                    return_value=scheduler)):
            runtime = Runtime(self.config_path)
            running = asyncio.create_task(runtime.run())
            started = asyncio.create_task(scheduler.started.wait())
            try:
                async with asyncio.timeout(5):
                    await asyncio.wait((running, started), return_when=asyncio.FIRST_COMPLETED)
                    if running.done():
                        running.result()
                    await started
            finally:
                runtime.stop()
                started.cancel()
                await asyncio.gather(started, return_exceptions=True)
                await running
            self.assertEqual(dict(os.environ), {"UNRELATED": "ambient"})
        self.assertEqual(len(capture.calls), 1)
        path, environment = capture.calls[0]
        self.assertEqual(path, self.config_path)
        self.assertIs(environment, os.environ)
