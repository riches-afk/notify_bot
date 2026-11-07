import asyncio
import threading

from relay_engine.infrastructure.sqlite_inbox import _SqliteInbox
from tests.infrastructure.routing_fixture import RoutingFixture


class RoutingGateFixture(RoutingFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        assert isinstance(self.repository, _SqliteInbox)
        self.connection = self.repository._session._connection
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.loop = asyncio.get_running_loop()
        self.traces: list[str] = []

        def pause() -> int:
            self.loop.call_soon_threadsafe(self.entered.set)
            if not self.release.wait(5):
                raise TimeoutError("test SQL gate timed out")
            return 0

        await self.connection.create_function("test_pause", 0, pause)
        await self.connection.set_trace_callback(self.traces.append)

    async def gate_commit(self) -> None:
        def trace(sql: str) -> None:
            self.traces.append(sql)
            if sql == "COMMIT":
                self.loop.call_soon_threadsafe(self.entered.set)
                if not self.release.wait(5):
                    raise TimeoutError("test COMMIT gate timed out")

        await self.connection.set_trace_callback(trace)
