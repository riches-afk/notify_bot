import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.infrastructure.json_logging import open_json_logger
from tests.infrastructure.test_json_logging_lifecycle import turn


class JsonLoggingShutdownTests(IsolatedAsyncioTestCase):
    async def test_drains_executor_off_loop_when_context_close_has_a_physical_tail(self) -> None:
        """Given held shutdown; When exiting; Then keep the loop live until physical drain."""
        await self._assert_shutdown_is_drained(cancellations=0)

    async def test_drains_executor_when_context_close_is_cancelled_repeatedly(self) -> None:
        """Given held shutdown; When cancelled twice; Then retain ownership until physical drain."""
        await self._assert_shutdown_is_drained(cancellations=2)

    async def _assert_shutdown_is_drained(self, *, cancellations: int) -> None:
        stream = StringIO()
        manager = open_json_logger("INFO", stream=stream)
        writer = await manager.__aenter__()
        executor = writer._executor
        original = ThreadPoolExecutor.shutdown
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        entered, release = asyncio.Event(), threading.Event()
        shutdown_threads: list[int] = []

        def shutdown(
            current: ThreadPoolExecutor, wait: bool = True, *, cancel_futures: bool = False,
        ) -> None:
            if current is executor:
                shutdown_threads.append(threading.get_ident())
                loop.call_soon_threadsafe(entered.set)
                if threading.get_ident() == loop_thread:
                    raise AssertionError("executor shutdown ran on the event-loop thread")
                if not release.wait(5):
                    raise TimeoutError("executor shutdown gate timed out")
            original(current, wait=wait, cancel_futures=cancel_futures)

        with patch.object(ThreadPoolExecutor, "shutdown", shutdown):
            closing = asyncio.create_task(manager.__aexit__(None, None, None))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                self.assertNotIn(loop_thread, shutdown_threads)
                owned_threads = tuple(thread for thread in threading.enumerate()
                                      if thread.name.startswith("relay-json-log"))
                self.assertTrue(owned_threads)
                await turn()
                self.assertFalse(closing.done())
                for _ in range(cancellations):
                    closing.cancel()
                    await turn()
                    self.assertFalse(closing.done())
                release.set()
                if cancellations:
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(closing, 5)
                else:
                    await asyncio.wait_for(closing, 5)
                self.assertFalse(any(thread.is_alive() for thread in owned_threads))
                self.assertFalse(stream.closed)
            finally:
                release.set()
                await asyncio.gather(closing, return_exceptions=True)
                await asyncio.to_thread(original, executor, wait=True)
