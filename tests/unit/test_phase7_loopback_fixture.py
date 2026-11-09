import asyncio
import json
import ssl
from contextlib import aclosing
from unittest import IsolatedAsyncioTestCase, TestCase

from websockets.asyncio.client import connect

from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonContent, SourceEvent
from relay_engine.domain.polling import SourceError
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from tests.manual.loopback_http import https_feed
from tests.manual.loopback_payloads import EventPlan
from tests.manual.loopback_ws import websocket_feed
from tests.manual.source_plugin import LoopbackHttpFactory


class PayloadTests(TestCase):
    def test_bounds_input_when_maximum_padding_is_requested(self) -> None:
        """Given the largest plan; When producing one item; Then wire/event bytes fit 1 KiB."""
        plan = EventPlan(total=5000, padding_bytes=768)

        record = plan.record("http", 4999)

        self.assertEqual(record["id"], "http-04999")
        self.assertLessEqual(len(json.dumps(record).encode()), 1024)
        event = SourceEvent(external_id="http-04999", content=JsonContent(value=record["body"]))
        self.assertLessEqual(len(event.model_dump_json().encode()), 1024)

    def test_rejects_plan_when_workload_or_padding_exceeds_fixture_bounds(self) -> None:
        """Given oversized fixture inputs; When constructing; Then reject before allocation."""
        for total, padding in ((5001, 0), (-1, 0), (1, 769), (1, -1)):
            with self.subTest(total=total, padding=padding), self.assertRaises(
                ValueConstraintError,
            ):
                EventPlan(total=total, padding_bytes=padding)


class HttpsFeedTests(IsolatedAsyncioTestCase):
    async def test_pages_on_demand_when_cursor_is_replayed_or_exhausted(self) -> None:
        """Given a cursor feed; When fetching/replaying; Then bounded pages retain stable IDs."""
        with https_feed(EventPlan(total=3), page_size=2, record_limit=2) as server:
            factory = LoopbackHttpFactory({"LOOPBACK_HTTP_CA": str(server.certificate_path)})
            source = factory.create(server.options())
            self.assertEqual((server.request_count, server.generated_events), (0, 0))

            async with aclosing(source):
                first = await source.fetch(None)
                replay = await source.fetch(None)
                last = await source.fetch(first.checkpoint)
                empty = await source.fetch(last.checkpoint)
                again = await source.fetch(empty.checkpoint)

            self.assertEqual(first, replay)
            self.assertEqual([event.external_id for event in first.events],
                             ["http-00000", "http-00001"])
            self.assertEqual(last.events[0].external_id, "http-00002")
            self.assertEqual(last.events[0].content, JsonContent(value={"receipt": "http-00002"}))
            self.assertEqual((empty.events, again.events), ((), ()))
            self.assertEqual((first.checkpoint, last.checkpoint, empty.checkpoint), ("2", "3", "3"))
            self.assertEqual((server.request_count, server.generated_events), (5, 5))
            self.assertEqual([record.cursor for record in server.records], [3, 3])
        self.assertFalse(server.thread.is_alive())

    async def test_rejects_untrusted_tls_when_default_http_factory_is_used(self) -> None:
        """Given a private CA; When using default HTTP verification; Then no request is admitted."""
        with https_feed(EventPlan(total=1)) as server:
            factory = HttpJsonPollFactory(SecretResolver({}), timeout_seconds=2)
            source = factory.create(server.options())

            async with aclosing(source):
                with self.assertRaises(SourceError) as raised:
                    await source.fetch(None)

            self.assertEqual(raised.exception.code, "request")
            self.assertEqual(server.request_count, 0)

    async def test_rejects_hostname_mismatch_when_explicit_ca_is_trusted(self) -> None:
        """Given the correct CA; When the IP SAN differs; Then hostname verification fails."""
        with https_feed(EventPlan(total=1)) as server:
            options = server.options().model_copy(update={"url": server.url.replace(
                "127.0.0.1", "localhost",
            )})
            source = LoopbackHttpFactory({
                "LOOPBACK_HTTP_CA": str(server.certificate_path),
            }).create(options)

            async with aclosing(source):
                with self.assertRaises(SourceError):
                    await source.fetch(None)

            self.assertEqual(server.request_count, 0)

    async def test_limits_generation_when_large_plan_fetches_one_page(self) -> None:
        """Given 5000 possible events; When fetching once; Then only 100 records are generated."""
        with https_feed(EventPlan(total=5000)) as server:
            source = LoopbackHttpFactory({
                "LOOPBACK_HTTP_CA": str(server.certificate_path),
            }).create(server.options())
            self.assertIsInstance(source, HttpJsonPollSource)

            async with aclosing(source):
                batch = await source.fetch(None)

            self.assertEqual((len(batch.events), batch.checkpoint), (100, "100"))
            self.assertEqual(server.generated_events, 100)


class WssFeedTests(IsolatedAsyncioTestCase):
    async def test_holds_connection_when_sequence_is_exhausted(self) -> None:
        """Given a bounded producer; When all frames arrive; Then remain connected until release."""
        before = asyncio.all_tasks()
        async with (
            asyncio.timeout(5), websocket_feed(EventPlan(total=3)) as feed,
            connect(feed.server.url, ssl=feed.server.ssl_context, proxy=None) as connection,
        ):
            frames = [json.loads(await connection.recv()) for _ in range(3)]
            await feed.producer.completed.wait()

            self.assertEqual([frame["id"] for frame in frames],
                             ["ws-00000", "ws-00001", "ws-00002"])
            self.assertEqual(frames[2]["body"], {"receipt": "ws-00002"})
            self.assertEqual(feed.producer.sent, 3)
            self.assertFalse(feed.producer.finished.is_set())
            self.assertEqual(feed.server.ssl_context.verify_mode, ssl.CERT_REQUIRED)
            self.assertEqual(feed.options().external_id_path, "id")
        self.assertTrue(feed.producer.finished.is_set())
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_drains_old_handler_when_client_reconnects_before_fixture_exit(self) -> None:
        """Given a closed peer; When reconnecting; Then replay IDs and drain the old handler."""
        async with asyncio.timeout(5), websocket_feed(EventPlan(total=1)) as feed:
            for _ in range(2):
                feed.producer.finished.clear()
                async with connect(
                    feed.server.url, ssl=feed.server.ssl_context, proxy=None,
                ) as connection:
                    frame = json.loads(await connection.recv())
                    self.assertEqual(frame["id"], "ws-00000")
                await feed.producer.finished.wait()

            self.assertEqual((feed.producer.connections, feed.producer.sent), (2, 2))
