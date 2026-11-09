import asyncio
import json
from contextlib import AsyncExitStack, aclosing
from unittest import IsolatedAsyncioTestCase, TestCase

from websockets.asyncio.client import connect

from relay_engine.domain.errors import ValueConstraintError
from tests.manual.loopback_http import https_feed
from tests.manual.loopback_payloads import EventPlan
from tests.manual.loopback_ws import websocket_feed
from tests.manual.source_plugin import LoopbackHttpFactory
from tests.manual.workload_stages import StageGate


class StageGateTests(TestCase):
    def test_rejects_regression_when_publication_has_advanced(self) -> None:
        """Given an advanced boundary; When moving backwards; Then reject the publication."""
        gate = StageGate(2)
        gate.publish_through(3)

        with self.assertRaises(ValueConstraintError):
            gate.publish_through(2)

        self.assertEqual(gate.available, 3)

    def test_rejects_bounds_when_publication_is_not_a_valid_index(self) -> None:
        """Given invalid boundaries; When constructing; Then reject before generation."""
        for available in (-1, 5001, True):
            with self.subTest(available=available), self.assertRaises(ValueConstraintError):
                StageGate(available)


class StagedProducerTests(IsolatedAsyncioTestCase):
    async def test_retains_cursor_when_https_reaches_publication_boundary(self) -> None:
        """Given two published IDs; When polling at the cap; Then return empty without waiting."""
        gate = StageGate(2)
        with https_feed(EventPlan(total=5), page_size=3, stage_gate=gate) as server:
            source = LoopbackHttpFactory({
                "LOOPBACK_HTTP_CA": str(server.certificate_path),
            }).create(server.options())
            async with asyncio.timeout(5), aclosing(source):
                first = await source.fetch(None)
                empty = await source.fetch(first.checkpoint)
                again = await source.fetch(empty.checkpoint)

            self.assertEqual([item.external_id for item in first.events],
                             ["http-00000", "http-00001"])
            self.assertEqual((empty.events, again.events), ((), ()))
            self.assertEqual((first.checkpoint, empty.checkpoint, again.checkpoint),
                             ("2", "2", "2"))
            self.assertEqual(server.generated_events, 2)
        self.assertFalse(server.thread.is_alive())

    async def test_resumes_cursor_when_parent_publishes_remaining_https_records(self) -> None:
        """Given a capped cursor; When the parent releases; Then continue stable IDs in place."""
        gate = StageGate(1)
        with https_feed(EventPlan(total=3), stage_gate=gate) as server:
            source = LoopbackHttpFactory({
                "LOOPBACK_HTTP_CA": str(server.certificate_path),
            }).create(server.options())
            async with asyncio.timeout(5), aclosing(source):
                first = await source.fetch(None)

                await asyncio.to_thread(gate.publish_through, 3)
                remaining = await source.fetch(first.checkpoint)
                replay = await source.fetch(first.checkpoint)

            self.assertEqual([item.external_id for item in remaining.events],
                             ["http-00001", "http-00002"])
            self.assertEqual((remaining, remaining.checkpoint), (replay, "3"))

    async def test_holds_wss_generation_when_boundary_precedes_next_frame(self) -> None:
        """Given a capped stream; When releasing from a thread; Then resume the same connection."""
        before = asyncio.all_tasks()
        gate = StageGate(1)
        async with (
            asyncio.timeout(5), websocket_feed(EventPlan(total=3), stage_gate=gate) as feed,
            connect(feed.server.url, ssl=feed.server.ssl_context, proxy=None) as connection,
        ):
            first = json.loads(await connection.recv())
            self.assertTrue(await asyncio.to_thread(gate.blocked.wait, 2))
            self.assertEqual(feed.producer.sent, 1)
            self.assertFalse(feed.producer.completed.is_set())

            await asyncio.to_thread(gate.publish_through, 3)
            remaining = [json.loads(await connection.recv()) for _ in range(2)]
            await feed.producer.completed.wait()

            self.assertEqual([first["id"], *(frame["id"] for frame in remaining)],
                             ["ws-00000", "ws-00001", "ws-00002"])
            self.assertEqual(feed.producer.connections, 1)
        self.assertEqual(asyncio.all_tasks(), before)
        self.assertEqual(gate.waiter_count, 0)

    async def test_drains_waiter_when_peer_closes_before_stage_release(self) -> None:
        """Given a capped frame; When reconnecting; Then drain old waiters and replay IDs."""
        gate = StageGate(1)
        async with asyncio.timeout(5), websocket_feed(EventPlan(total=2), stage_gate=gate) as feed:
            for _ in range(2):
                gate.blocked.clear()
                feed.producer.finished.clear()
                async with connect(
                    feed.server.url, ssl=feed.server.ssl_context, proxy=None,
                ) as connection:
                    self.assertEqual(json.loads(await connection.recv())["id"], "ws-00000")
                    self.assertTrue(await asyncio.to_thread(gate.blocked.wait, 2))
                await feed.producer.finished.wait()
                self.assertEqual(gate.waiter_count, 0)

            self.assertEqual((feed.producer.connections, feed.producer.sent), (2, 2))

    async def test_drains_waiter_when_fixture_exits_with_unpublished_frames(self) -> None:
        """Given an idle producer; When the fixture exits; Then close without generating."""
        before = asyncio.all_tasks()
        gate = StageGate(0)
        async with asyncio.timeout(5), AsyncExitStack() as connections:
            async with websocket_feed(EventPlan(total=3), stage_gate=gate) as feed:
                await connections.enter_async_context(connect(
                    feed.server.url, ssl=feed.server.ssl_context, proxy=None,
                ))
                self.assertTrue(await asyncio.to_thread(gate.blocked.wait, 2))

            self.assertEqual(feed.producer.sent, 0)
            self.assertTrue(feed.producer.finished.is_set())
        self.assertEqual(gate.waiter_count, 0)
        self.assertEqual(asyncio.all_tasks(), before)
