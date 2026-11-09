import asyncio
import gc
import threading
import weakref
from io import StringIO
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.json_logging import open_json_logger
from tests.infrastructure.test_json_logging import PrivateOutcome, parsed


async def turn() -> None:
    ready = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(ready.set_result, None)
    await ready


class HeldStream(StringIO):
    def __init__(self, *, hold_flush: bool = False, error: Exception | None = None) -> None:
        super().__init__()
        self.loop = asyncio.get_running_loop()
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.hold_flush = hold_flush
        self.error = error
        self.thread_ids: set[int] = set()

    def hold(self) -> None:
        self.thread_ids.add(threading.get_ident())
        self.loop.call_soon_threadsafe(self.entered.set)
        if not self.release.wait(5):
            raise TimeoutError("worker gate timed out")
        if self.error is not None:
            raise self.error

    def write(self, value: str) -> int:
        if not self.hold_flush:
            self.hold()
        return super().write(value)

    def flush(self) -> None:
        if self.hold_flush:
            self.hold()
        super().flush()


class BrokenStream(StringIO):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    def write(self, value: str) -> int:
        raise self.error


class JsonLoggingLifecycleTests(IsolatedAsyncioTestCase):
    async def test_drains_write_when_publish_is_cancelled_repeatedly(self) -> None:
        """Given held I/O; When cancelled twice; Then retain serialization until drain."""
        stream = HeldStream()
        async with open_json_logger("INFO", stream=stream) as writer:
            first = asyncio.create_task(writer.publish((), timestamp_ms=1, phase="starting"))
            second: asyncio.Task[None] | None = None
            try:
                await asyncio.wait_for(stream.entered.wait(), 5)
                second = asyncio.create_task(writer.publish((), timestamp_ms=2, phase="running"))
                for _ in range(2):
                    first.cancel()
                    await turn()
                    self.assertFalse(first.done())
                    self.assertFalse(second.done())
                stream.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(first, 5)
                await asyncio.wait_for(second, 5)
            finally:
                stream.release.set()
                await asyncio.gather(first, *(() if second is None else (second,)),
                                     return_exceptions=True)

        self.assertEqual([record["phase"] for record in parsed(stream)], ["starting", "running"])
        self.assertEqual(len(stream.thread_ids), 1)
        self.assertNotIn(threading.get_ident(), stream.thread_ids)

    async def test_drains_handler_when_context_close_is_cancelled_repeatedly(self) -> None:
        """Given a held final flush; When close is cancelled twice; Then drain before releasing."""
        stream = HeldStream(hold_flush=True)
        closed = asyncio.Event()

        async def own() -> None:
            try:
                async with open_json_logger("INFO", stream=stream):
                    return
            finally:
                closed.set()

        task = asyncio.create_task(own())
        try:
            await asyncio.wait_for(stream.entered.wait(), 5)
            for _ in range(2):
                task.cancel()
                await turn()
                self.assertFalse(closed.is_set())
            stream.release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        finally:
            stream.release.set()
            await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(closed.is_set())
        self.assertFalse(stream.closed)

    async def test_counts_failure_when_write_or_closed_stream_is_unavailable(self) -> None:
        """Given known stream failures; When publishing; Then count without dumping errors."""
        closed = StringIO()
        closed.close()
        for stream in (BrokenStream(OSError("private-error-canary")), closed):
            stderr = StringIO()
            with self.subTest(stream=type(stream).__name__), patch("sys.stderr", stderr):
                async with open_json_logger("INFO", stream=stream) as writer:
                    await writer.publish((), timestamp_ms=1234, phase="running")
                    self.assertGreaterEqual(writer.failures, 1)
                    self.assertRaises(AttributeError, setattr, writer, "failures", 0)
                self.assertEqual(stderr.getvalue(), "")

    async def test_waits_for_publish_when_context_exits_with_write_in_progress(self) -> None:
        """Given an active write; When context exits; Then keep the handler alive until drain."""
        stream = HeldStream()
        manager = open_json_logger("INFO", stream=stream)
        writer = await manager.__aenter__()
        publishing = asyncio.create_task(writer.publish((), timestamp_ms=1, phase="running"))
        closing: asyncio.Task[bool | None] | None = None
        try:
            await asyncio.wait_for(stream.entered.wait(), 5)
            closing = asyncio.create_task(manager.__aexit__(None, None, None))
            await turn()
            self.assertFalse(closing.done())
            stream.release.set()
            await asyncio.wait_for(publishing, 5)
            await asyncio.wait_for(closing, 5)
        finally:
            stream.release.set()
            await asyncio.gather(publishing, *(() if closing is None else (closing,)),
                                 return_exceptions=True)
            if closing is None:
                await manager.__aexit__(None, None, None)
        self.assertEqual([record["phase"] for record in parsed(stream)], ["running"])
        self.assertEqual(writer.failures, 0)

    async def test_preserves_primary_when_known_close_failure_follows_body_fatal(self) -> None:
        """Given a runtime fatal and closed stream; When closing; Then preserve the fatal object."""
        stream = StringIO()
        stream.close()
        primary = RuntimeError("private-main-error")

        with self.assertRaises(RuntimeError) as raised:
            async with open_json_logger("INFO", stream=stream):
                raise primary

        self.assertIs(raised.exception, primary)

    async def test_propagates_bug_when_open_stream_raises_value_error(self) -> None:
        """Given a trusted open-stream bug; When publishing; Then propagate rather than count it."""
        error = ValueError("trusted-stream-bug")
        async with open_json_logger("INFO", stream=BrokenStream(error)) as writer:
            with self.assertRaises(ValueError) as raised:
                await writer.publish((), timestamp_ms=1234, phase="running")
            self.assertIs(raised.exception, error)
            self.assertEqual(writer.failures, 0)

    async def test_collects_late_failure_when_cancelled_writer_finishes_with_os_error(self) -> None:
        """Given late I/O failure; When cancelled twice; Then count after drain without noise."""
        stream = HeldStream(error=OSError("private-late-canary"))
        stderr = StringIO()
        with patch("sys.stderr", stderr), self.assertNoLogs("asyncio", level="ERROR"):
            async with open_json_logger("INFO", stream=stream) as writer:
                task = asyncio.create_task(writer.publish((), timestamp_ms=1, phase="running"))
                try:
                    await asyncio.wait_for(stream.entered.wait(), 5)
                    for _ in range(2):
                        task.cancel()
                        await turn()
                        self.assertFalse(task.done())
                    stream.release.set()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, 5)
                    self.assertEqual(writer.failures, 1)
                finally:
                    stream.release.set()
                    await asyncio.gather(task, return_exceptions=True)
            del task
            gc.collect()
            await turn()
        self.assertEqual(stderr.getvalue(), "")

    async def test_bounds_batch_when_input_exceeds_supported_limit(self) -> None:
        """Given bounded/excessive batches; When publishing; Then accept 4096 and reject more."""
        stream = StringIO()
        records = (PollingReport("feed", "poll_ok"),) * 4096
        async with open_json_logger("INFO", stream=stream) as writer:
            await writer.publish(records, timestamp_ms=1234)
            with self.assertRaises(ValueConstraintError):
                await writer.publish(records + records[:1], timestamp_ms=1234)
        self.assertEqual(len(parsed(stream)), 4096)

    async def test_releases_records_when_batches_finish_and_handler_closes(self) -> None:
        """Given repeated batches; When closed; Then retain neither reports nor stream."""
        stream = StringIO()
        stream_ref = weakref.ref(stream)
        async with open_json_logger("INFO", stream=stream) as writer:
            for _ in range(3):
                record = PrivateOutcome("commit_batch", 1, offered=1)
                reference = weakref.ref(record)
                await writer.publish((record,), timestamp_ms=1234)
                del record
                gc.collect()
                self.assertIsNone(reference())
        self.assertFalse(stream.closed)
        del stream
        gc.collect()
        self.assertIsNone(stream_ref())
        with self.assertRaises(ValueConstraintError):
            await writer.publish((), timestamp_ms=1234, phase="running")
