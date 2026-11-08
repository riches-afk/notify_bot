import asyncio

from websockets.asyncio.server import ServerConnection

from relay_engine.application.streaming import open_streaming
from relay_engine.domain.models import TextContent
from relay_engine.infrastructure.config import parse_configuration
from tests.application.streaming_wss_fixture import StreamingWssFixture
from tests.sources.ws_fixture import wss_server


class StreamingPressureTests(StreamingWssFixture):
    async def test_resumes_wss_when_real_backlog_drains_after_held_deliveries(self) -> None:
        """Given held fake sends; When durable backlog drains; Then reconnect WSS and deliver."""
        connections = 0
        delivery_release = asyncio.Event()
        closed_connections: asyncio.Queue[int] = asyncio.Queue(maxsize=4)

        async def handler(connection: ServerConnection) -> None:
            nonlocal connections
            connections += 1
            attempt = connections
            await connection.recv()
            await connection.send('{"id":"A","body":{"title":"alpha"}}')
            if attempt == 1:
                await server.release.wait()
            await connection.send('{"id":"B","body":{"title":"beta"}}')
            if attempt > 1:
                await connection.send('{"id":"C","body":{"title":"gamma"}}')
            await connection.wait_closed()
            closed_connections.put_nowait(attempt)

        async with asyncio.timeout(35), wss_server(handler) as server:
            factory = self.websocket_factory(server)
            base = self.configuration(server.url)
            workers = base.config.workers.model_copy(update={
                "backlog_soft_limit": 3, "backlog_hard_limit": 3,
            })
            parsed = parse_configuration(
                base.config.model_copy(update={"workers": workers}).model_dump_json(),
                self.registry, {"WS_AUTH": "names-only", "FIRST_URL": "fake", "SECOND_URL": "fake"},
            )
            try:
                async with open_streaming(
                    self.settings, parsed=parsed, secrets=self.secrets, reporter=self.poll_reports,
                    stream_reporter=self.stream_reports, registry=self.registry, jitter=lambda: 1,
                ) as session:
                    self.clients.clients[-1].gate = delivery_release
                    async with self.running(session) as running:
                        first = await self.requests(2)
                        server.release.set()
                        hard = await self.stream_reports.wait("backlog_hard")
                        await self.stream_reports.wait("gap_risk", "backpressure")
                        assert hard.backlog is not None
                        self.assertGreaterEqual(hard.backlog, 3)
                        self.assertGreaterEqual(await session.repository.count_backlog(), 3)
                        self.assertEqual(self.clients.clients[-1].active, 2)
                        self.assertEqual(await closed_connections.get(), 1)
                        self.assertEqual(connections, 1)
                        self.assertFalse(running.done())
                        delivery_release.set()
                        resumed = await self.stream_reports.wait("backlog_resumed")
                        assert resumed.backlog is not None
                        self.assertLess(resumed.backlog, 3)
                        remainder = await self.requests(4)
                        self.assertCountEqual(
                            [(request.target_id, request.content) for request in first + remainder],
                            [(target, TextContent(text=title)) for target in ("first", "second")
                             for title in ("alpha", "beta", "gamma")],
                        )
                        self.assertGreaterEqual(connections, 2)
                        self.assertFalse(running.done())
                    self.assertEqual(await session.repository.count_backlog(), 0)
                self.assertEqual(len(self.clients.clients[-1].sent), 6)
                self.assert_closed(factory)
            finally:
                server.release.set()
                delivery_release.set()
        await self.assert_drained()
