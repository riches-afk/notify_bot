import asyncio
from unittest.mock import patch

from relay_engine.domain.routing_errors import RoutingFailure
from relay_engine.infrastructure.sqlite_inbox import _SqliteInbox
from tests.infrastructure.routing_gate import RoutingGateFixture


class RoutingFailureCancellationTests(RoutingGateFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.failure = RoutingFailure("snapshot_incompatible")
        for _ in range(self.policy.max_attempts - 1):
            await self.repository.fail_routing(self.message.id, self.failure)
        self.traces.clear()

    async def test_undoes_death_when_dlq_insert_is_cancelled_repeatedly(self) -> None:
        """Given queued DLQ SQL; When cancelled twice; Then rollback death before retry proceeds."""
        before = self.rows("SELECT * FROM incoming_events")
        self.sql("""CREATE TRIGGER pause_dlq BEFORE INSERT ON dead_letters
            BEGIN SELECT test_pause(); END;""")
        writer = asyncio.create_task(self.repository.fail_routing(self.message.id, self.failure))
        await asyncio.wait_for(self.entered.wait(), 5)
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        try:
            with patch.object(self.connection, "rollback", rollback):
                writer.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                writer.cancel()
                barrier = asyncio.Event()
                self.loop.call_soon(barrier.set)
                await barrier.wait()
                assert isinstance(self.repository, _SqliteInbox)
                self.assertTrue(self.repository._session._lock.locked())
                self.assertFalse(writer.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
        finally:
            self.release.set()

        self.assertEqual(self.rows("SELECT * FROM incoming_events"), before)
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)
        self.assertFalse(self.connection.in_transaction)
        await self.repository.fail_routing(self.message.id, self.failure)
        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("dead", 3),))
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 1)

    async def test_recovers_one_dlq_when_failure_commit_is_cancelled_then_reopened(self) -> None:
        """Given queued death COMMIT; When cancelled and reopened; Then retain exactly one DLQ."""
        await self.gate_commit()
        writer = asyncio.create_task(self.repository.fail_routing(self.message.id, self.failure))
        await asyncio.wait_for(self.entered.wait(), 5)
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        try:
            with patch.object(self.connection, "rollback", rollback):
                writer.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
        finally:
            self.release.set()
        before = self.rows("SELECT * FROM dead_letters")
        await self.repositories.aclose()
        reopened = await self.open_repository()

        await reopened.fail_routing(self.message.id, self.failure)

        self.assertEqual(self.rows("SELECT * FROM dead_letters"), before)
        self.assertEqual(len(before), 1)
        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("dead", 3),))
