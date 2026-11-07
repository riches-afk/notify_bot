import asyncio
from unittest.mock import patch

from relay_engine.infrastructure.sqlite_inbox import _SqliteInbox
from tests.infrastructure.routing_fixture import intent
from tests.infrastructure.routing_gate import RoutingGateFixture


class RoutingCancellationTests(RoutingGateFixture):
    async def test_drains_before_unlocking_when_completion_is_cancelled_twice(self) -> None:
        """Given a queued second insert; When cancelled twice; Then rollback before replay."""
        self.sql("""CREATE TRIGGER pause_target BEFORE INSERT ON deliveries
            WHEN NEW.target_id = 'second' BEGIN SELECT test_pause(); END;""")
        writer = asyncio.create_task(self.repository.complete_routing(
            self.message.id, (intent(), intent("second"))
        ))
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
                survivor = asyncio.create_task(self.repository.complete_routing(
                    self.message.id, (intent("survivor"),)
                ))
                barrier = asyncio.Event()
                self.loop.call_soon(barrier.set)
                await barrier.wait()
                assert isinstance(self.repository, _SqliteInbox)
                self.assertTrue(self.repository._session._lock.locked())
                self.assertFalse(writer.done())
                self.assertFalse(survivor.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
                await asyncio.wait_for(survivor, 5)
        finally:
            self.release.set()

        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(self.rows("SELECT target_id FROM deliveries"), (("survivor",),))
        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("routed", 0),))
        boundaries = [
            sql for sql in self.traces if sql in {"BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"}
        ]
        self.assertEqual(boundaries, ["BEGIN IMMEDIATE", "ROLLBACK", "BEGIN IMMEDIATE", "COMMIT"])

    async def test_recovers_committed_fanout_when_cancellation_follows_queued_commit(self) -> None:
        """Given a queued COMMIT; When cancelled and reopened; Then recover the saved decision."""
        await self.gate_commit()
        writer = asyncio.create_task(self.repository.complete_routing(
            self.message.id, (intent(), intent("second"))
        ))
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
                self.assertFalse(writer.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
        finally:
            self.release.set()
        self.assertFalse(self.connection.in_transaction)
        before = self.rows("SELECT * FROM deliveries ORDER BY target_id")
        await self.repositories.aclose()
        reopened = await self.open_repository()

        await reopened.complete_routing(self.message.id,
                                        (intent(text="changed"), intent("late")))

        self.assertEqual(self.rows("SELECT * FROM deliveries ORDER BY target_id"), before)
        self.assertEqual(len(before), 2)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")
        self.assertEqual(await reopened.get_checkpoint("feed"), {"page": 1})
        self.assertEqual(await reopened.load_snapshot(self.snapshot.config_hash), self.snapshot)
