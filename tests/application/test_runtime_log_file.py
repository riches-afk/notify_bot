import asyncio
import json
from contextlib import chdir
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.runtime import Runtime
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.runtime_status import RuntimePhase
from relay_engine.infrastructure.json_log_format import Report
from relay_engine.infrastructure.json_logging import JsonLogWriter


class RuntimeLogFileTests(IsolatedAsyncioTestCase):
    async def test_writes_file_only_when_real_runtime_uses_relative_log_file(self) -> None:
        """Given real composition; When stopped cleanly; Then write lifecycle only to the file."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir(mode=0o700)
            (workspace / "logs").mkdir(mode=0o700)
            log_file = workspace / "logs" / "relay.jsonl"
            config_directory = root / "configuration"
            config_directory.mkdir(mode=0o700)
            config = config_directory / "relay.yaml"
            config.write_text(json.dumps({
                "schema_version": 1,
                "engine": {"log_file": "logs/relay.jsonl", "log_level": "DEBUG"},
                "storage": {"sqlite_path": str(root / "relay.db")},
            }), encoding="utf-8")
            runtime = Runtime(config)
            stdout, stderr = StringIO(), StringIO()
            original = JsonLogWriter.publish

            async def publish(
                writer: JsonLogWriter, records: tuple[Report, ...], *, timestamp_ms: int,
                metrics: tuple[tuple[str, int], ...] = (), phase: RuntimePhase | None = None,
            ) -> None:
                await original(writer, records, timestamp_ms=timestamp_ms,
                               metrics=metrics, phase=phase)
                if phase == "running":
                    runtime.stop()

            with (chdir(workspace), patch("sys.stderr", stderr), patch("sys.stdout", stdout),
                  patch.object(JsonLogWriter, "publish", publish)):
                await asyncio.wait_for(runtime.run(), 10)

            content = log_file.read_text(encoding="utf-8")
            records = [json.loads(line) for line in content.splitlines()]
            self.assertEqual(stderr.getvalue(), "")
            self.assertEqual(stdout.getvalue(), "")
            phases = [record["phase"] for record in records if "phase" in record]
            self.assertIn("running", phases)
            self.assertEqual(phases[-1], "stopped")
            self.assertTrue(any("stage" in record and record["level"] == "DEBUG"
                                for record in records))
            self.assertFalse(stderr.closed)
            self.assertFalse(stdout.closed)

    async def test_skips_pipeline_when_log_open_fails(self) -> None:
        """Given a missing parent; When Runtime starts; Then reject before factory/DB admission."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "relay.yaml"
            database = root / "relay.db"
            config.write_text(json.dumps({
                "schema_version": 1, "engine": {"log_file": str(root / "missing" / "private-log")},
                "storage": {"sqlite_path": str(database)},
            }), encoding="utf-8")
            target = "relay_engine.application.runtime_services.RuntimeServices._pipeline"
            with patch(target) as pipe:
                with self.assertRaises(ConfigurationError) as raised:
                    await Runtime(config).run()

                pipe.assert_not_called()
            self.assertEqual(str(raised.exception),
                             "invalid configuration at engine.log_file: cannot open log file")
            self.assertFalse(database.exists())

    async def test_keeps_owner_intact_when_runtime_log_selects_lock(self) -> None:
        """Given owner lock as log file; When Runtime starts; Then refuse before append."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "relay.db"
            lock = root / ".relay.db.runtime" / "owner.lock"
            config = root / "relay.yaml"
            config.write_text(json.dumps({
                "schema_version": 1, "engine": {"log_file": str(lock)},
                "storage": {"sqlite_path": str(database)},
            }), encoding="utf-8")

            with self.assertRaises(ConfigurationError):
                await Runtime(config).run()

            self.assertEqual(lock.read_bytes(), b"")
            self.assertFalse(database.exists())
