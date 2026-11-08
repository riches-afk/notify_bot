import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from unittest import IsolatedAsyncioTestCase

import httpx

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.polling import SourceError
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.sources.http_json_poll import HttpJsonPollSource


@dataclass(slots=True)
class FailingCloseStream(httpx.AsyncByteStream):
    body: bytes
    release: asyncio.Event | None = None
    close_started: asyncio.Event = field(default_factory=asyncio.Event)
    close_finished: asyncio.Event = field(default_factory=asyncio.Event)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.body

    async def aclose(self) -> None:
        self.close_started.set()
        if self.release is not None:
            await self.release.wait()
        logging.getLogger("httpcore.http11").warning("synthetic-private-close-marker")
        self.close_finished.set()
        raise httpx.ReadError("synthetic-private-close-marker")


class HttpPollCleanupTests(IsolatedAsyncioTestCase):
    async def test_normalizes_error_when_response_close_fails(self) -> None:
        """Given early or EOF cleanup; When SDK close fails; Then expose a safe error."""
        for status, body, limit in (
            (503, b"[]", 8192), (200, b"[]" + b" " * 8192, 2), (200, b"[]", 8192),
        ):
            stream = FailingCloseStream(body)

            def handle(
                request: httpx.Request, status: int = status, stream: FailingCloseStream = stream,
            ) -> httpx.Response:
                return httpx.Response(status, stream=stream, request=request)

            source = HttpJsonPollSource(
                HttpExecutionSettings(
                    "https://fixture.invalid/events", "payload", "json",
                    max_decoded_response_bytes=limit,
                ),
                SecretResolver({}), client_factory=lambda: httpx.AsyncClient(
                    transport=httpx.MockTransport(handle), trust_env=False,
                ),
            )
            try:
                with self.subTest(status=status, limit=limit):
                    with self.assertRaises(SourceError) as raised:
                        await source.fetch(None)
                    self.assertEqual(raised.exception.code, "request")
                    self.assertNotIn("synthetic-private", str(raised.exception))
                    self.assertTrue(raised.exception.__suppress_context__)
                    self.assertTrue(stream.close_finished.is_set())
            finally:
                await source.aclose()

    async def test_drains_and_filters_when_cancelled_response_close_later_fails(self) -> None:
        """Given blocked cleanup; When repeatedly cancelled; Then drain and normalize privately."""
        release = asyncio.Event()
        stream = FailingCloseStream(b"[]", release=release)

        def handle(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, stream=stream, request=request)

        source = HttpJsonPollSource(
            HttpExecutionSettings("https://fixture.invalid/events", "payload", "json"),
            SecretResolver({}), client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(handle), trust_env=False,
            ),
        )
        loop = asyncio.get_running_loop()
        previous_handler = loop.get_exception_handler()
        diagnostics: list[str] = []

        def report[Value](loop: asyncio.AbstractEventLoop, context: dict[str, Value]) -> None:
            diagnostics.append(str(context.get("message")))

        loop.set_exception_handler(report)
        with self.assertLogs(level="DEBUG") as captured:
            fetching = asyncio.create_task(source.fetch(None))
            try:
                await stream.close_started.wait()
                for _ in range(3):
                    fetching.cancel()
                    tick = loop.create_future()
                    loop.call_soon(tick.set_result, None)
                    await tick
                    self.assertFalse(fetching.done())
                logging.getLogger("relay.cleanup").warning("outside-cleanup-marker")
                release.set()
                with self.assertRaises(SourceError) as raised:
                    await fetching
                self.assertEqual(raised.exception.code, "request")
                self.assertTrue(stream.close_finished.is_set())
                self.assertEqual(diagnostics, [])
            finally:
                release.set()
                await asyncio.gather(fetching, return_exceptions=True)
                await source.aclose()
                loop.set_exception_handler(previous_handler)
        self.assertNotIn("synthetic-private-close-marker", "\n".join(captured.output))
        self.assertIn("outside-cleanup-marker", "\n".join(captured.output))
