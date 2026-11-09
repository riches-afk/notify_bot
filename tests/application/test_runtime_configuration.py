import asyncio
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.runtime import Runtime
from relay_engine.domain.errors import ConfigurationError

RELAY_PATH = Path(__file__).resolve().parents[2] / "src"

if TYPE_CHECKING:
    from relay_engine.domain.runtime_status import RuntimePhase
    from relay_engine.infrastructure.json_log_format import Report


class RuntimeConfigurationTests(IsolatedAsyncioTestCase):
    async def test_has_no_resource_effects_when_configuration_is_invalid(self) -> None:
        """Given invalid input; When constructing then running; Then open no pipeline or sidecar."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            database = Path(directory) / "data" / "relay.db"
            path.write_text(f"schema_version: 2\nstorage:\n  sqlite_path: {database}\n",
                            encoding="utf-8")
            def entries() -> tuple[Path, ...]:
                return tuple(Path(directory).iterdir())

            before = await asyncio.to_thread(entries)
            runtime = Runtime(path)
            self.assertEqual(await asyncio.to_thread(entries), before)

            with self.assertRaises(ConfigurationError):
                await runtime.run()

            self.assertEqual(await asyncio.to_thread(entries), before)

    async def test_import_stays_cold_when_configuration_is_missing(self) -> None:
        """Given a fresh process; When importing and rejecting missing config; Then load no SDK."""
        code = """import asyncio, sys
from pathlib import Path
from relay_engine.application.runtime import Runtime
from relay_engine.domain.errors import ConfigurationError
async def main():
    runtime = Runtime(Path('missing-config.yaml'))
    try:
        await runtime.run()
    except ConfigurationError:
        assert not any(name in sys.modules for name in
                       ('apprise', 'httpx', 'websockets', 'apscheduler', 'aiosqlite'))
        print('cold-rejection')
    else:
        raise AssertionError('missing configuration accepted')
asyncio.run(main())
"""
        with TemporaryDirectory() as directory:
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(RELAY_PATH)
            process = await asyncio.create_subprocess_exec(
                "timeout", "15s", sys.executable, "-c", code, cwd=directory, env=environment,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), 20)

        self.assertEqual((process.returncode, stdout, stderr), (0, b"cold-rejection\n", b""))

    async def test_parses_once_before_default_composition_when_configuration_is_valid(self) -> None:
        """Given real configuration; When starting default composition; Then parse once and run."""
        from relay_engine.application.config_check import check_configuration
        from relay_engine.application.runtime_support import streaming_session
        from relay_engine.infrastructure.json_logging import JsonLogWriter

        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            database = Path(directory) / "relay.db"
            path.write_text(f"schema_version: 1\nstorage:\n  sqlite_path: {database}\n",
                            encoding="utf-8")
            runtime = Runtime(path)
            entered = asyncio.Event()
            original = JsonLogWriter.publish

            async def publish(
                writer: JsonLogWriter, records: tuple["Report", ...], *, timestamp_ms: int,
                metrics: tuple[tuple[str, int], ...] = (), phase: "RuntimePhase | None" = None,
            ) -> None:
                await original(writer, records, timestamp_ms=timestamp_ms,
                               metrics=metrics, phase=phase)
                if phase == "running":
                    entered.set()

            with (patch("relay_engine.application.runtime.check_configuration",
                        wraps=check_configuration) as checked,
                  patch("relay_engine.application.runtime.streaming_session",
                        wraps=streaming_session),
                  patch.object(JsonLogWriter, "publish", publish)):
                running = asyncio.create_task(runtime.run())
                try:
                    await asyncio.wait_for(entered.wait(), 10)
                    checked.assert_called_once_with(path)
                finally:
                    runtime.stop()
                    await asyncio.wait_for(running, 5)
