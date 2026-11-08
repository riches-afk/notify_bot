import asyncio
from http import HTTPStatus
from queue import Queue

from websockets.asyncio.server import ServerConnection
from websockets.http11 import Request, Response

from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.models import TextContent
from tests.application.streaming_wss_fixture import ObservedHttpFactory, StreamingWssFixture
from tests.sources.http_fixture import HttpResponse, https_server
from tests.sources.ws_fixture import wss_server


class StreamingMixedTests(StreamingWssFixture):
    async def test_keeps_https_polling_when_wss_handshakes_fail_then_recover(self) -> None:
        """Given native HTTPS and denied WSS; When WSS recovers; Then both share a live pipeline."""
        accept = asyncio.Event()
        attempts: asyncio.Queue[str] = asyncio.Queue(maxsize=32)
        subscriptions: asyncio.Queue[str | bytes] = asyncio.Queue(maxsize=2)

        def handshake(connection: ServerConnection, request: Request) -> Response | None:
            attempts.put_nowait(request.headers["Authorization"])
            if not accept.is_set():
                return connection.respond(HTTPStatus.SERVICE_UNAVAILABLE, "synthetic-denial")
            return None

        async def handler(connection: ServerConnection) -> None:
            subscriptions.put_nowait(await connection.recv())
            await connection.send('{"id":"W1","body":{"title":"websocket"}}')
            await connection.wait_closed()

        async with asyncio.timeout(45), wss_server(
            handler, process_request=handshake,
        ) as websocket:
            with https_server() as https:
                https.records = Queue(maxsize=32)
                ws_factory = self.websocket_factory(websocket)
                http_factory = ObservedHttpFactory(https, HttpJsonPollFactory(self.secrets))
                self.registry.register("sources", "http_json_poll", http_factory)
                parsed = self.configuration(websocket.url, https.url)
                for response in (
                    HttpResponse(status=500),
                    HttpResponse(body=b'{"items":[{"id":"H1","body":{"title":"http-one"}}],'
                                      b'"next":"page-2"}'),
                    HttpResponse(body=b'{"items":[{"id":"H1","body":{"title":"http-one"}}],'
                                      b'"next":"page-3"}'),
                    HttpResponse(body=b'{"items":[{"id":"bad","body":{"title":"reject"}}]}'),
                    HttpResponse(body=b'{"items":[{"id":"H2","body":{"title":"http-two"}}],'
                                      b'"next":null}'),
                ):
                    https.enqueue(response)
                for _ in range(20):
                    https.enqueue(HttpResponse(body=b'{"items":[],"next":null}'))

                async with open_streaming(
                    self.settings, parsed=parsed, secrets=self.secrets, reporter=self.poll_reports,
                    stream_reporter=self.stream_reports, registry=self.registry, jitter=lambda: 1,
                ) as session:
                    self.assertTrue(https.records.empty())
                    self.assertTrue(attempts.empty())
                    async with self.running(session) as running:
                        await self.poll_reports.wait("poll_failed", "response")
                        self.assertIsNone(await session.repository.get_checkpoint("feed"))
                        await self.poll_reports.wait("poll_ok")
                        self.assertEqual(await session.repository.get_checkpoint("feed"), "page-2")
                        first = await self.requests(2)
                        await self.poll_reports.wait("poll_ok")
                        self.assertEqual(await session.repository.get_checkpoint("feed"), "page-3")
                        await self.poll_reports.wait("poll_failed", "checkpoint")
                        self.assertEqual(await session.repository.get_checkpoint("feed"), "page-3")
                        await self.poll_reports.wait("poll_ok")
                        second = await self.requests(2)
                        self.assertEqual(await session.repository.get_checkpoint("feed"), "page-3")
                        self.assertCountEqual([request.content for request in first + second], [
                            TextContent(text="http-one"), TextContent(text="http-one"),
                            TextContent(text="http-two"), TextContent(text="http-two"),
                        ])
                        await self.stream_reports.wait("stream_failed", "response")
                        await self.stream_reports.wait("stream_failed", "response")
                        self.assertGreaterEqual(attempts.qsize(), 2)
                        self.assertTrue(subscriptions.empty())
                        self.assertGreaterEqual(sum(
                            report.code == "stream_failed" and report.reason == "response"
                            for report in self.stream_reports.items
                        ), 2)
                        self.assertFalse(running.done())
                        accept.set()
                        await self.stream_reports.wait("stream_ok")
                        live = await self.requests(2)
                        await self.poll_reports.wait("poll_ok")
                        self.assertFalse(running.done())
                        self.assertEqual([request.content for request in live], [
                            TextContent(text="websocket"), TextContent(text="websocket"),
                        ])
                    self.assertEqual(await session.repository.count_backlog(), 0)
                    self.assertEqual(await session.repository.get_checkpoint("feed"), "page-3")
                    self.assertIsNone(await session.repository.get_checkpoint("stream"))
                self.assertEqual(len(self.clients.clients[-1].sent), 6)
                self.assertEqual(len({request.event_id
                                      for request in self.clients.clients[-1].sent}), 3)
                self.assertEqual([https.records.get_nowait().query for _ in range(5)], [
                    "", "", "cursor=page-2", "cursor=page-3", "cursor=page-3",
                ])
                self.assertEqual(subscriptions.get_nowait(), '{"op":"subscribe"}')
                self.assertEqual(
                    {attempts.get_nowait() for _ in range(attempts.qsize())},
                    {"synthetic-wss-auth"},
                )
                self.assert_closed(ws_factory)
                self.assertTrue(all(source._closed and source._client is None
                                    for source in http_factory.sources))
        await self.assert_drained()
