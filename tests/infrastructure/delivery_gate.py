import asyncio
import threading
from unittest.mock import patch

from relay_engine.infrastructure.sqlite_delivery import _SqliteDelivery
from tests.infrastructure.delivery_fixture import DeliveryFixture


class DeliveryGateFixture(DeliveryFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        assert isinstance(self.repository, _SqliteDelivery)
        self.session = self.repository._session
        self.connection = self.session._connection
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.loop = asyncio.get_running_loop()
        self.traces: list[str] = []

        def pause() -> int:
            self.loop.call_soon_threadsafe(self.entered.set)
            if not self.release.wait(5):
                raise TimeoutError("test delivery SQL gate timed out")
            return 0

        await self.connection.create_function("test_delivery_pause", 0, pause)
        await self.connection.set_trace_callback(self.traces.append)

    async def gate_commit(self) -> None:
        def trace(sql: str) -> None:
            self.traces.append(sql)
            if sql == "COMMIT":
                self.loop.call_soon_threadsafe(self.entered.set)
                if not self.release.wait(5):
                    raise TimeoutError("test delivery COMMIT gate timed out")

        await self.connection.set_trace_callback(trace)

    async def cancel_at_gate[T](self, writer: asyncio.Task[T]) -> None:
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", rollback):
                writer.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                writer.cancel()
                barrier = asyncio.Event()
                self.loop.call_soon(barrier.set)
                await barrier.wait()
                self.assertTrue(self.session._lock.locked())
                self.assertFalse(writer.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
        finally:
            self.release.set()
        self.assertFalse(self.connection.in_transaction)
