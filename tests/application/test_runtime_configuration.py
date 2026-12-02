import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.config_check import capture_configuration, check_configuration
from relay_engine.application.runtime import Runtime
from relay_engine.contracts.observability import RuntimePublisher
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config_schema import MatrixConfig, RelayConfig, StorageConfig
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.application.polling_fixture import GatedScheduler

RELAY_PATH = Path(__file__).resolve().parents[2] / "src"

if TYPE_CHECKING:
    from relay_engine.domain.runtime_status import RuntimePhase
    from relay_engine.infrastructure.json_log_format import Report


class RuntimeConfigurationTests(IsolatedAsyncioTestCase):
    async def test_has_no_resource_effects_when_configuration_is_invalid(self) -> None:
        """Given invalid input; When constructing then running; Then open no pipeline or sidecar."""
        with TemporaryDirectory(prefix="runtime-configuration-") as directory:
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
        with TemporaryDirectory(prefix="runtime-configuration-") as directory:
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
        from relay_engine.application.config_check import check_configuration_text
        from relay_engine.application.runtime_support import streaming_session
        from relay_engine.infrastructure.json_logging import JsonLogWriter

        with TemporaryDirectory(prefix="runtime-configuration-") as directory:
            path = Path(directory) / "config.yaml"
            database = Path(directory) / "relay.db"
            text = f"schema_version: 1\nstorage:\n  sqlite_path: {database}\n"
            path.write_text(text, encoding="utf-8")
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

            with (patch("relay_engine.application.runtime.check_configuration_text",
                        wraps=check_configuration_text) as checked,
                  patch("relay_engine.application.runtime.streaming_session",
                        wraps=streaming_session),
                  patch.object(JsonLogWriter, "publish", publish)):
                running = asyncio.create_task(runtime.run())
                try:
                    await asyncio.wait_for(entered.wait(), 10)
                    checked.assert_called_once_with(text, environment=os.environ)
                finally:
                    runtime.stop()
                    await asyncio.wait_for(running, 5)

    async def test_keeps_captured_document_when_path_changes_after_owner_acquisition(self) -> None:
        # Given
        with TemporaryDirectory(prefix="runtime-capture-") as directory:
            root = Path(directory)
            matrix = root / "matrix"
            matrix.mkdir(mode=0o700)
            other = root / "other-matrix"
            other.mkdir(mode=0o700)
            database = root / "inbox.db"
            path = root / "relay.yaml"
            config = RelayConfig(schema_version=1, storage=StorageConfig(sqlite_path=str(database)),
                                 matrix=MatrixConfig(base_path=str(matrix)))
            text = config.model_dump_json()
            path.write_text(text, encoding="utf-8")
            replacement = config.model_copy(update={
                "storage": StorageConfig(sqlite_path=str(root / "other.db")),
                "matrix": MatrixConfig(base_path=str(other)),
            }).model_dump_json()

            @asynccontextmanager
            async def reserve(selected: Path) -> AsyncIterator[RuntimePublisher]:
                async with open_runtime_owner(selected) as publisher:
                    path.write_text(replacement, encoding="utf-8")
                    yield publisher

            runtime = Runtime(path)
            scheduler = GatedScheduler()
            original = scheduler.start

            def start() -> None:
                original()
                runtime.stop()

            # When
            with (patch("relay_engine.infrastructure.runtime_sidecar.open_runtime_owner", reserve),
                  patch("relay_engine.application.streaming.ApsPollingScheduler",
                        return_value=scheduler), patch.object(scheduler, "start", start)):
                await runtime.run()
            # Then
            self.assertTrue(database.is_file())
            self.assertFalse((root / "other.db").exists())
            self.assertTrue((matrix / ".maintenance.lock").is_file())
            self.assertEqual(tuple(other.iterdir()), ())

    async def test_keeps_capture_structural_when_plugin_and_secret_preflight_are_unavailable(
        self,
    ) -> None:
        # Given
        with TemporaryDirectory(prefix="runtime-capture-") as directory:
            path = Path(directory) / "relay.yaml"
            path.write_text("schema_version: 1\nsources:\n  - id: feed\n"
                            "    plugin: unavailable\n    options: {private: '${ENV:UNSET}'}\n",
                            encoding="utf-8")
            # When
            with patch.object(Registry, "discover", side_effect=AssertionError("plugin preflight")):
                captured = capture_configuration(path)
            # Then
            self.assertEqual(captured.config.sources[0].plugin, "unavailable")
            self.assertEqual(captured.config.sources[0].options, {"private": "${ENV:UNSET}"})

    async def test_keeps_config_check_cold_when_matrix_root_has_no_coordination_state(self) -> None:
        # Given
        with TemporaryDirectory(prefix="runtime-cold-check-") as directory:
            root = Path(directory)
            path = root / "relay.yaml"
            matrix = root / "matrix"
            matrix.mkdir(mode=0o700)
            path.write_text(f"schema_version: 1\nmatrix: {{base_path: {matrix}}}\n",
                            encoding="utf-8")
            # When
            checked = check_configuration(path, environment={})
            # Then
            self.assertEqual(checked.config.clients, ())
            self.assertEqual(tuple(matrix.iterdir()), ())
