import asyncio
from unittest.mock import patch

from relay_engine.clients.apprise_api import NotifyBase, NotifyFormat
from relay_engine.domain.errors import ValueConstraintError
from tests.application.blocking_fixture import BlockingOperation, turn
from tests.clients.apprise_fixture import AppriseFixture, request


class AppriseLifecycleTests(AppriseFixture):
    async def test_drains_send_when_client_close_is_repeatedly_cancelled(self) -> None:
        """Given an active send; When closing is cancelled; Then drain before rejecting close."""
        operation = BlockingOperation()

        def notify(notifier: NotifyBase, *, body: str, title: str,
                   body_format: NotifyFormat) -> bool:
            operation()
            return True

        close: asyncio.Task[None] | None = None
        with patch.object(NotifyBase, "notify", new=notify):
            job = asyncio.create_task(self.client.send(request()))
            try:
                await operation.entered.wait()
                close = asyncio.create_task(self.client.aclose())
                await turn()
                close.cancel()
                await turn()
                close.cancel()
                await turn()
                self.assertFalse(close.done())
                with self.assertRaises(ValueConstraintError):
                    await self.client.send(request())
            finally:
                operation.release.set()
                await job
                if close is not None:
                    await asyncio.gather(close, return_exceptions=True)
        assert close is not None
        self.assertTrue(close.cancelled())
        self.assertEqual(self.client._inflight, 0)
        self.assertEqual(self.runner._active, {})

    async def test_drains_validation_when_client_is_closed_during_secret_lookup(self) -> None:
        """Given accepted validation; When closing; Then await its worker without notifying."""
        operation = BlockingOperation()
        original = self.client._secrets.get

        def get(name: str) -> str:
            operation()
            return original(name)

        close: asyncio.Task[None] | None = None
        with patch.object(self.client._secrets, "get", new=get):
            job = asyncio.create_task(
                self.client.validate_destination({"url_env": "TEST_DESTINATION"}),
            )
            try:
                await operation.entered.wait()
                close = asyncio.create_task(self.client.aclose())
                await turn()
                self.assertFalse(close.done())
                with self.assertRaises(ValueConstraintError):
                    await self.client.validate_destination({"url_env": "TEST_DESTINATION"})
            finally:
                operation.release.set()
                await job
                if close is not None:
                    await close
        self.assertEqual(self.server.records.qsize(), 0)
        self.assertTrue(self.client._idle.is_set())

    async def test_retains_physical_http_when_deadline_expires_after_request(self) -> None:
        """Given a real pending HTTP response; When deadline expires; Then drain and time out."""
        self.server.release.clear()
        deadline = asyncio.timeout(None)

        async def attempt() -> None:
            async with deadline:
                await self.client.send(request())

        job = asyncio.create_task(attempt())
        try:
            await self.server.arrived.wait()
            deadline.reschedule(asyncio.get_running_loop().time())
            await turn()
            await turn()
            self.assertFalse(job.done())
            self.assertEqual(len(self.runner._active), 1)
        finally:
            self.server.release.set()
            with self.assertRaises(TimeoutError):
                await job
        self.assertEqual(self.server.records.qsize(), 1)
        self.assertEqual(self.runner._active, {})
