import asyncio

from websockets.asyncio.server import ServerConnection

from relay_engine.application.streaming import open_streaming
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonContent, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config import parse_configuration
from tests.application.streaming_wss_fixture import StreamingWssFixture
from tests.sources.ws_fixture import wss_server


class StreamingWssTests(StreamingWssFixture):
    async def test_deduplicates_and_drains_when_wss_reconnects_and_database_reopens(self) -> None:
        """Given verified WSS; When peers replay on reconnect/restart; Then fan out only once."""
        handshakes: asyncio.Queue[tuple[str, str | bytes]] = asyncio.Queue(maxsize=4)
        connections = 0

        async def handler(connection: ServerConnection) -> None:
            nonlocal connections
            connections += 1
            assert connection.request is not None
            handshakes.put_nowait((connection.request.headers["Authorization"],
                                   await connection.recv()))
            if connections == 1:
                await connection.send('{"id":"A","body":{"title":"alpha"}}')
                await connection.send("{broken")
                await connection.send('{"id":17,"body":{"title":"invalid"}}')
                await connection.send('{"id":"A","body":{"title":"alpha"}}')
                await connection.close()
            else:
                await connection.send('{"id":"A","body":{"title":"alpha"}}')
                await connection.send('{"id":"B","body":{"title":"beta"}}')
                await connection.wait_closed()

        async with asyncio.timeout(40), wss_server(handler) as server:
            factory = self.websocket_factory(server)
            parsed = self.configuration(server.url)
            async with open_streaming(
                self.settings, parsed=parsed, secrets=self.secrets, reporter=self.poll_reports,
                stream_reporter=self.stream_reports, registry=self.registry, jitter=lambda: 1,
            ) as session:
                self.assertEqual(connections, 0)
                self.assertTrue(handshakes.empty())
                self.assertEqual(
                    await session.repository.load_snapshot(parsed.snapshot.config_hash),
                    parsed.snapshot,
                )
                checkpoint: BatchCommit[DedupPolicy] = BatchCommit(
                    "stream", SourceBatch(events=(), has_checkpoint=True, checkpoint="keep-me"),
                    parsed.snapshot.config_hash, ExternalIdDedup(),
                )
                await session.repository.commit_batch(checkpoint)
                async with self.running(session) as running:
                    await self.stream_reports.wait("gap_risk", "disconnect")
                    await self.stream_reports.wait("stream_ok")
                    await self.stream_reports.wait("stream_ok")
                    sent = await self.requests(4)
                    self.assertFalse(running.done())
                    self.assertCountEqual(
                        [(request.target_id, request.content) for request in sent],
                        [(target, TextContent(text=title)) for target in ("first", "second")
                         for title in ("alpha", "beta")],
                    )
                    self.assertEqual(len({request.event_id for request in sent}), 2)
                    self.assertEqual(len({request.delivery_id for request in sent}), 4)
                self.assertEqual(await session.repository.get_checkpoint("stream"), "keep-me")
                self.assertEqual(await session.repository.count_backlog(), 0)
                self.assertEqual(await session.repository.list_due_events(2**62, 50), ())

            self.assertEqual(connections, 2)
            self.assertEqual([handshakes.get_nowait() for _ in range(2)], [
                ("synthetic-wss-auth", '{"op":"subscribe"}'),
                ("synthetic-wss-auth", '{"op":"subscribe"}'),
            ])
            self.assertEqual(
                [report.reason for report in self.stream_reports.items
                 if report.code == "frame_rejected"], ["decode", "mapping"],
            )
            self.assertEqual(sum(report.code == "stream_ok"
                                 for report in self.stream_reports.items), 4)
            self.assertIn("stream_ended", [report.code for report in self.stream_reports.items])
            self.assert_closed(factory)
            restarted_reports = type(self.stream_reports)()
            async with open_streaming(
                self.settings, parsed=parsed, secrets=self.secrets, reporter=self.poll_reports,
                stream_reporter=restarted_reports, registry=self.registry, jitter=lambda: 1,
            ) as reopened:
                async with self.running(reopened):
                    await restarted_reports.wait("stream_ok")
                    await restarted_reports.wait("stream_ok")
                self.assertEqual(await reopened.repository.get_checkpoint("stream"), "keep-me")
                self.assertEqual(await reopened.repository.count_backlog(), 0)
                replay: BatchCommit[DedupPolicy] = BatchCommit(
                    "stream", SourceBatch(events=tuple(SourceEvent(
                        external_id=identity, content=JsonContent(value={"title": title}),
                    ) for identity, title in (("A", "alpha"), ("B", "beta")))),
                    parsed.snapshot.config_hash, ExternalIdDedup(),
                )
                self.assertEqual(await reopened.repository.commit_batch(replay), 0)
            self.assertEqual([len(client.sent) for client in self.clients.clients], [4, 0])
            self.assertEqual(connections, 3)
            self.assert_closed(factory)
        await self.assert_drained()

    async def test_uses_historical_rules_when_event_predates_current_wss_config(self) -> None:
        """Given an old durable event; When current WSS runs; Then route each bound snapshot."""
        async def handler(connection: ServerConnection) -> None:
            await connection.recv()
            await connection.send('{"id":"live","body":{"title":"live"}}')
            await connection.wait_closed()

        async with asyncio.timeout(25), wss_server(handler) as server:
            factory = self.websocket_factory(server)
            current = self.configuration(server.url)
            historical = parse_configuration(
                current.config.model_dump_json().replace("{title}", "historical {title}"),
                self.registry, {"WS_AUTH": "names-only", "FIRST_URL": "fake", "SECOND_URL": "fake"},
            )
            async with open_streaming(
                self.settings, parsed=current, secrets=self.secrets, reporter=self.poll_reports,
                stream_reporter=self.stream_reports, registry=self.registry,
            ) as session:
                await session.repository.persist_snapshot(historical.snapshot)
                commit: BatchCommit[DedupPolicy] = BatchCommit(
                    "stream", SourceBatch(events=(SourceEvent(
                        external_id="old", content=JsonContent(value={"title": "old"}),
                    ),)), historical.snapshot.config_hash, ExternalIdDedup(),
                )
                await session.repository.commit_batch(commit)
                async with self.running(session):
                    sent = await self.requests(4)
                self.assertCountEqual([request.content for request in sent], [
                    TextContent(text="historical old"), TextContent(text="historical old"),
                    TextContent(text="live"), TextContent(text="live"),
                ])
            self.assert_closed(factory)
        await self.assert_drained()
