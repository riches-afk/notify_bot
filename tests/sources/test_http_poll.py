import asyncio
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import JsonContent, TextContent
from relay_engine.domain.polling import SourceError
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from tests.sources.http_fixture import HttpResponse, ResponseGate, https_server
from tests.sources.http_poll_fixture import poll_source


class HttpPollTests(IsolatedAsyncioTestCase):
    async def test_preserves_order_when_records_arrive_reversed(self) -> None:
        """Given reversed records; When fetching HTTPS; Then preserve order and typed fields."""
        with https_server() as server:
            server.enqueue(HttpResponse(body=(
                b'[{"id":" second ","at":"2026-01-01T02:00:00+02:00","payload":null},'
                b'{"id":"first","at":"2026-01-01T00:00:00Z","payload":{"ok":true}}]'
            )))
            settings = HttpExecutionSettings(
                server.url, "payload", "json", external_id_path="id", occurred_at_path="at",
            )
            async with poll_source(server, settings) as source:
                batch = await source.fetch(None)
            self.assertEqual([event.external_id for event in batch.events], [" second ", "first"])
            self.assertEqual(batch.events[0].content, JsonContent(value=None))
            self.assertEqual(batch.events[1].content, JsonContent(value={"ok": True}))
            self.assertEqual(batch.events[0].occurred_at, datetime(2026, 1, 1, tzinfo=UTC))
            self.assertFalse(batch.has_checkpoint)
            self.assertEqual(server.records.qsize(), 1)

    async def test_returns_verbatim_text_when_content_is_string(self) -> None:
        """Given whitespace text; When mapping; Then preserve every character."""
        with https_server() as server:
            server.enqueue(HttpResponse(body=b'[{"payload":"  hello\\n"}]'))
            async with poll_source(
                server, HttpExecutionSettings(server.url, "payload", "text"),
            ) as source:
                batch = await source.fetch(None)
            self.assertEqual(batch.events[0].content, TextContent(text="  hello\n"))

    async def test_rejects_status_when_response_is_not_success(self) -> None:
        """Given failure or redirect; When fetching; Then reject without retry or redirect."""
        with https_server() as server:
            for status in (401, 429, 500, 301, 302, 307, 308):
                server.enqueue(HttpResponse(
                    status=status, body=b"private-body",
                    headers=(("Location", server.url + "/must-not-follow"),),
                ))
                with self.subTest(status=status):
                    async with poll_source(server) as source:
                        with self.assertRaises(SourceError) as raised:
                            await source.fetch(None)
                    self.assertEqual(raised.exception.code, "response")
                    self.assertNotIn("private", str(raised.exception))
                    self.assertEqual(server.records.get_nowait().path, "/private-path")
                    self.assertTrue(server.records.empty())

    async def test_times_out_when_https_response_is_gated(self) -> None:
        """Given a blocked response; When the read budget expires; Then return a safe error."""
        gate = ResponseGate()
        with https_server() as server:
            server.enqueue(HttpResponse(body=b"[]", gate=gate))
            try:
                async with poll_source(
                    server, HttpExecutionSettings(
                        server.url, "payload", "json", timeout_seconds=.05,
                    ),
                ) as source:
                    with self.assertRaises(SourceError) as raised:
                        await source.fetch(None)
                self.assertEqual(raised.exception.code, "request")
                self.assertTrue(gate.entered.is_set())
            finally:
                gate.release.set()

    async def test_propagates_cancellation_when_request_is_active(self) -> None:
        """Given a real request; When cancelled; Then propagate cancellation rather than error."""
        gate = ResponseGate()
        with https_server() as server:
            server.enqueue(HttpResponse(body=b"[]", gate=gate))
            async with poll_source(server) as source:
                task = asyncio.create_task(source.fetch(None))
                try:
                    self.assertTrue(await asyncio.to_thread(gate.entered.wait, 2))
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                finally:
                    gate.release.set()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_rejects_certificate_when_using_default_client(self) -> None:
        """Given an untrusted certificate; When fetching by default; Then enforce TLS trust."""
        with https_server() as server:
            source = HttpJsonPollSource(
                HttpExecutionSettings(server.url, "payload", "json"), SecretResolver({}),
            )
            try:
                with self.assertRaises(SourceError) as raised:
                    await source.fetch(None)
                self.assertEqual(raised.exception.code, "request")
                self.assertTrue(server.records.empty())
            finally:
                await source.aclose()
