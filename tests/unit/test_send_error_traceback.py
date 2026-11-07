from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.domain.errors import SendError


class SendErrorTracebackTests(TestCase):
    def test_preserves_error_when_context_manager_restores_traceback(self) -> None:
        """Given a send error; When crossing contextlib; Then retain the original exception."""
        @contextmanager
        def managed_context() -> Iterator[None]:
            yield

        error = SendError("unknown")

        with self.assertRaises(SendError) as raised, managed_context():
            raise error

        self.assertIs(raised.exception, error)


class AsyncSendErrorTracebackTests(IsolatedAsyncioTestCase):
    async def test_preserves_error_when_async_context_manager_restores_traceback(self) -> None:
        """Given a send error; When crossing async contextlib; Then retain its identity."""
        @asynccontextmanager
        async def managed_context() -> AsyncIterator[None]:
            yield

        error = SendError("transient", 1.5)

        with self.assertRaises(SendError) as raised:
            async with managed_context():
                raise error

        self.assertIs(raised.exception, error)
