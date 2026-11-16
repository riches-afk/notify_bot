import asyncio
import threading
from io import StringIO
from pathlib import Path
from typing import Literal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.infrastructure.json_logging import open_json_logger
from tests.infrastructure.test_json_logging_lifecycle import turn

type Operation = Literal["open", "write", "flush", "close"]


class OwnedFileProbe(StringIO):
    def __init__(self, operation: Operation) -> None:
        super().__init__()
        self.operation = operation
        self.loop = asyncio.get_running_loop()
        self.loop_thread = threading.get_ident()
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.threads: set[int] = set()
        self.admitted = False

    def visit(self, operation: Operation) -> None:
        current = threading.get_ident()
        if current == self.loop_thread:
            raise AssertionError("owned file I/O ran on the event loop")
        self.threads.add(current)
        if operation == self.operation:
            self.loop.call_soon_threadsafe(self.entered.set)
            if not self.release.wait(5):
                raise TimeoutError("owned file gate timed out")

    def open(self, path: str, database: Path | None) -> "OwnedFileProbe":
        self.visit("open")
        return self

    def write(self, value: str) -> int:
        self.visit("write")
        return super().write(value)

    def flush(self) -> None:
        self.visit("flush")
        super().flush()

    def close(self) -> None:
        self.visit("close")
        super().close()


class JsonLoggingFileLifecycleTests(IsolatedAsyncioTestCase):
    async def own(self, probe: OwnedFileProbe, stream: StringIO) -> None:
        async with open_json_logger("INFO", stream=stream, log_file="probe") as writer:
            probe.admitted = True
            if probe.operation in ("write", "flush"):
                await writer.publish((), timestamp_ms=1, phase="running")

    async def test_drains_owned_io_when_each_operation_is_cancelled_repeatedly(self) -> None:
        """Given held file I/O; When cancelled twice; Then drain offloop before file close."""
        operations: tuple[Operation, ...] = ("open", "write", "flush", "close")
        for operation in operations:
            probe = OwnedFileProbe(operation)
            stream = StringIO()
            with (self.subTest(operation=operation),
                  patch("relay_engine.infrastructure.json_logging.open_log_file", probe.open)):
                task = asyncio.create_task(self.own(probe, stream))
                try:
                    await asyncio.wait_for(probe.entered.wait(), 5)
                    for _ in range(2):
                        task.cancel()
                        await turn()
                        self.assertFalse(task.done())
                        self.assertFalse(probe.closed)
                    probe.release.set()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, 5)
                finally:
                    probe.release.set()
                    await asyncio.gather(task, return_exceptions=True)

                self.assertTrue(probe.closed)
                self.assertFalse(stream.closed)
                self.assertEqual(stream.getvalue(), "")
                self.assertEqual(len(probe.threads), 1)
                self.assertEqual(probe.admitted, operation != "open")

    async def test_preserves_fatal_when_owned_close_has_known_io_failure(self) -> None:
        """Given body fatal and a file close error; When closing; Then count and preserve fatal."""
        class CloseErrorFile(StringIO):
            def close(self) -> None:
                if not self.closed:
                    super().close()
                    raise OSError("private-close-canary")

        stream, file = StringIO(), CloseErrorFile()
        primary = RuntimeError("primary-canary")
        with (patch("relay_engine.infrastructure.json_logging.open_log_file", return_value=file),
              self.assertRaises(RuntimeError) as raised):
            async with open_json_logger("INFO", stream=stream, log_file="probe") as writer:
                raise primary

        self.assertIs(raised.exception, primary)
        self.assertEqual(writer.failures, 1)
        self.assertTrue(file.closed)
        self.assertFalse(stream.closed)
        self.assertEqual(stream.getvalue(), "")

    async def test_counts_file_failure_when_console_fallback_is_forbidden(self) -> None:
        """Given a broken file; When publishing; Then count file errors without console fallback."""
        class BrokenFile(StringIO):
            def write(self, value: str) -> int:
                raise OSError("private-write-canary")

            def flush(self) -> None:
                raise OSError("private-flush-canary")

        stream, stderr, file = StringIO(), StringIO(), BrokenFile()
        with (patch("relay_engine.infrastructure.json_logging.open_log_file", return_value=file),
              patch("sys.stderr", stderr)):
            async with open_json_logger("INFO", stream=stream, log_file="probe") as writer:
                await writer.publish((), timestamp_ms=1, phase="running")
                self.assertEqual(writer.failures, 2)

        self.assertEqual(writer.failures, 3)
        self.assertEqual(stream.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")
        self.assertTrue(file.closed)
        self.assertFalse(stream.closed)
