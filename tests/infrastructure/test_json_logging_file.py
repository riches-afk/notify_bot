import json
import os
import stat
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.json_log_format import LogLevel
from relay_engine.infrastructure.json_logging import open_json_logger
from tests.infrastructure.test_json_logging import common


class UntouchedStream(StringIO):
    def write(self, value: str) -> int:
        raise AssertionError("file-only logging wrote to a console stream")

    def flush(self) -> None:
        raise AssertionError("file-only logging flushed a console stream")


class JsonLoggingFileTests(IsolatedAsyncioTestCase):
    async def test_appends_json_when_file_replaces_default_stderr(self) -> None:
        """Given existing JSONL; When logging twice; Then append UTF-8 without console output."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "relay.jsonl"
            prefix = '{"previous":"\u00e9"}\n'
            path.write_text(prefix, encoding="utf-8")
            stderr = StringIO()

            with patch("sys.stderr", stderr):
                for _ in range(2):
                    async with open_json_logger("INFO", log_file=str(path)) as writer:
                        await writer.publish((PollingReport("feed", "poll_ok"),),
                                             timestamp_ms=1234, phase="running",
                                             metrics=(("inbound_inserted_total", 2),))

            content = path.read_text(encoding="utf-8")
            self.assertTrue(content.startswith(prefix))
            self.assertEqual([json.loads(line) for line in content[len(prefix):].splitlines()], [
                common("polling") | {"source_id": "feed", "code": "poll_ok"},
                common("metrics") | {"counts": {"inbound_inserted_total": 2}},
                common("runtime") | {"phase": "running"},
            ] * 2)
            self.assertEqual(stderr.getvalue(), "")
            self.assertFalse(stderr.closed)

    async def test_filters_file_when_each_existing_level_is_selected(self) -> None:
        """Given mixed levels and a stream; When using a file; Then filter only file output."""
        levels: tuple[LogLevel, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
        with TemporaryDirectory() as directory:
            for level, expected in zip(levels, (3, 3, 2, 1, 0), strict=True):
                path = Path(directory) / f"{level}.jsonl"
                stream = StringIO()
                with self.subTest(level=level):
                    async with open_json_logger(level, stream=stream, log_file=str(path)) as writer:
                        await writer.publish((PollingReport("feed", "poll_ok"),
                                              StreamReport("feed", "reconnect_scheduled")),
                                             timestamp_ms=1234, phase="failed")

                    self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), expected)
                    self.assertEqual(stream.getvalue(), "")
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                    self.assertFalse(stream.closed)

    async def test_ignores_console_when_file_is_configured(self) -> None:
        """Given failing console probes; When using a file; Then never write, flush or own them."""
        with TemporaryDirectory() as directory:
            for supplied in (False, True):
                path = Path(directory) / f"{supplied}.jsonl"
                stream, stderr = UntouchedStream(), UntouchedStream()
                with self.subTest(supplied=supplied), patch("sys.stderr", stderr):
                    async with open_json_logger("INFO", stream=stream if supplied else None,
                                                log_file=str(path)) as writer:
                        await writer.publish((PollingReport("feed", "poll_ok"),),
                                             timestamp_ms=1234, phase="running",
                                             metrics=(("inbound_inserted_total", 2),))
                        self.assertEqual(writer.failures, 0)

                    self.assertEqual(writer.failures, 0)
                    content = path.read_text(encoding="utf-8")
                    self.assertEqual(len(content.splitlines()), 3)
                    self.assertEqual(json.loads(content.splitlines()[-1])["phase"], "running")
                    self.assertFalse(stream.closed)
                    self.assertFalse(stderr.closed)

    async def test_rejects_endpoint_when_symlink_hardlink_or_fifo_is_selected(self) -> None:
        """Given unsafe endpoints; When opening logging; Then fail safely without modifying them."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target"
            target.write_bytes(b"private-original")
            link, hardlink, fifo = root / "symlink", root / "hardlink", root / "fifo"
            link.symlink_to(target)
            hardlink.hardlink_to(target)
            os.mkfifo(fifo)
            for path in (link, hardlink, fifo, root, root / "missing" / "log"):
                with self.subTest(path=path.name):
                    with self.assertRaises(ConfigurationError) as raised:
                        async with open_json_logger("INFO", stream=StringIO(), log_file=str(path)):
                            self.fail("unsafe log endpoint accepted")
                    self.assertEqual(str(raised.exception),
                                     "invalid configuration at engine.log_file: "
                                     "cannot open log file")
            self.assertEqual(target.read_bytes(), b"private-original")

    async def test_rejects_artifacts_when_database_or_owner_paths_are_selected(self) -> None:
        """Given reserved DB/owner names; When opening logging; Then create or append nothing."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "relay.db"
            sidecar = root / ".relay.db.runtime"
            sidecar.mkdir()
            paths = (database, *(root / f"relay.db{suffix}"
                                 for suffix in ("-wal", "-shm", "-journal")),
                     sidecar / "owner.lock", sidecar / "snapshot.json", sidecar / "new-log")
            for existing in (False, True):
                for path in paths:
                    if existing:
                        path.write_bytes(b"unchanged")
                    with (self.subTest(path=path.name, existing=existing),
                          self.assertRaises(ConfigurationError)):
                        async with open_json_logger("INFO", stream=StringIO(), log_file=str(path),
                                                    database=database):
                            self.fail("reserved artifact accepted")

                    if existing:
                        self.assertEqual(path.read_bytes(), b"unchanged")
                    else:
                        self.assertFalse(path.exists())
