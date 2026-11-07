import asyncio
import threading
from contextlib import AsyncExitStack

from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin
from relay_engine.infrastructure.sqlite_dlq_requeue import _SqliteDlqAdministrator
from tests.infrastructure.dlq_fixture import DlqFixture


class DlqGateFixture(DlqFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.admins = await self.stack.enter_async_context(AsyncExitStack())
        self.admin = await self.admins.enter_async_context(open_dlq_admin(
            self.settings, clock=lambda: self.now,
        ))
        assert isinstance(self.admin, _SqliteDlqAdministrator)
        self.session = self.admin._session
        self.connection = self.session._connection
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.loop = asyncio.get_running_loop()

        def pause() -> int:
            self.loop.call_soon_threadsafe(self.entered.set)
            if not self.release.wait(5):
                raise TimeoutError("test SQL gate timed out")
            return 0

        await self.connection.create_function("test_pause", 0, pause)

    async def gate_commit(self) -> None:
        def trace(sql: str) -> None:
            if sql == "COMMIT":
                self.loop.call_soon_threadsafe(self.entered.set)
                if not self.release.wait(5):
                    raise TimeoutError("test COMMIT gate timed out")

        await self.connection.set_trace_callback(trace)
