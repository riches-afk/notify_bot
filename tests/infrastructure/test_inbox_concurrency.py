import asyncio
import threading

from relay_engine.domain.models import SourceBatch
from relay_engine.infrastructure.sqlite_inbox import _SqliteInbox
from tests.infrastructure.inbox_fixture import InboxFixture, event


class InboxConcurrencyTests(InboxFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        assert isinstance(self.repository, _SqliteInbox)
        self.connection = self.repository._session._connection
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        loop = asyncio.get_running_loop()

        def pause() -> int:
            loop.call_soon_threadsafe(self.entered.set)
            if not self.release.wait(5):
                raise TimeoutError("test gate timed out")
            return 0

        await self.connection.create_function("test_pause", 0, pause)
        self.sql("""CREATE TRIGGER pause_insert BEFORE INSERT ON incoming_events
            WHEN NEW.external_id = 'pause' BEGIN SELECT test_pause(); END;""")

    async def test_serializes_transactions_when_a_second_batch_arrives_mid_insert(self) -> None:
        """Given a blocked real insert; When another batch arrives; Then transactions stay whole."""
        traces: list[str] = []
        await self.connection.set_trace_callback(traces.append)
        first = asyncio.create_task(self.repository.commit_batch(self.commit(SourceBatch(
            events=(event("first"), event("pause")), has_checkpoint=True, checkpoint=1
        ))))
        await asyncio.wait_for(self.entered.wait(), 5)
        second_started = asyncio.Event()

        async def commit_second() -> int:
            second_started.set()
            return await self.repository.commit_batch(self.commit(SourceBatch(
                events=(event("second"),), has_checkpoint=True, checkpoint=2
            )))

        try:
            second = asyncio.create_task(commit_second())
            await second_started.wait()
            self.assertFalse(second.done())
            self.assertEqual(self.scalar("SELECT count(*) FROM incoming_events"), 0)
        finally:
            self.release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 5)

        boundaries = [sql for sql in traces if sql in {"BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"}]
        self.assertEqual(boundaries, ["BEGIN IMMEDIATE", "COMMIT", "BEGIN IMMEDIATE", "COMMIT"])
        self.assertEqual(await self.repository.get_checkpoint("feed"), 2)

    async def test_hides_partial_batch_when_repository_read_arrives_mid_transaction(self) -> None:
        """Given one uncommitted row; When a repository read starts; Then it waits for commit."""
        writer = asyncio.create_task(self.repository.commit_batch(self.commit(SourceBatch(
            events=(event("first"), event("pause"))
        ))))
        await asyncio.wait_for(self.entered.wait(), 5)
        started = asyncio.Event()

        async def read() -> int:
            started.set()
            return len(await self.repository.list_due_events(self.now, 10))

        try:
            reader = asyncio.create_task(read())
            await started.wait()
            self.assertFalse(reader.done())
        finally:
            self.release.set()

        self.assertEqual(await asyncio.wait_for(reader, 5), 2)
        await writer

    async def test_drains_rollback_before_unlocking_when_cancelled_repeatedly(self) -> None:
        """Given a queued insert; When cancelled twice; Then drain rollback before unlocking."""
        assert isinstance(self.repository, _SqliteInbox)
        first = asyncio.create_task(self.repository.commit_batch(self.commit(SourceBatch(
            events=(event("first"), event("pause")), has_checkpoint=True, checkpoint="cancelled"
        ))))
        await asyncio.wait_for(self.entered.wait(), 5)
        rollback_queued = asyncio.Event()
        original_rollback = self.connection.rollback

        async def rollback() -> None:
            rollback_queued.set()
            await original_rollback()

        from unittest.mock import patch

        try:
            with patch.object(self.connection, "rollback", rollback):
                first.cancel()
                await asyncio.wait_for(rollback_queued.wait(), 5)
                first.cancel()
                second = asyncio.create_task(self.repository.commit_batch(self.commit(SourceBatch(
                    events=(event("survivor"),), has_checkpoint=True, checkpoint="survivor"
                ))))
                barrier = asyncio.Event()
                asyncio.get_running_loop().call_soon(barrier.set)
                await barrier.wait()
                self.assertTrue(self.repository._session._lock.locked())
                self.assertFalse(first.done())
                self.assertFalse(second.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(first, 5)
                self.assertEqual(await asyncio.wait_for(second, 5), 1)
        finally:
            self.release.set()

        messages = await self.repository.list_due_events(self.now, 10)
        self.assertEqual(tuple(message.content.text for message in messages
                               if message.content.kind == "text"), ("hello",))
        self.assertEqual(self.scalar("SELECT external_id FROM incoming_events"), "survivor")
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(await self.repository.get_checkpoint("feed"), "survivor")

    async def test_drains_queued_begin_when_cancelled_before_begin_returns(self) -> None:
        """Given a queued BEGIN; When cancelled; Then rollback it before allowing another batch."""
        loop = asyncio.get_running_loop()

        def pause_begin(sql: str) -> None:
            if sql == "BEGIN IMMEDIATE":
                loop.call_soon_threadsafe(self.entered.set)
                if not self.release.wait(5):
                    raise TimeoutError("test gate timed out")

        await self.connection.set_trace_callback(pause_begin)
        writer = asyncio.create_task(self.repository.commit_batch(self.commit(
            SourceBatch(events=(event("never-inserted"),))
        )))
        await asyncio.wait_for(self.entered.wait(), 5)
        rollback_queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            rollback_queued.set()
            await original()

        from unittest.mock import patch

        try:
            with patch.object(self.connection, "rollback", rollback):
                writer.cancel()
                await asyncio.wait_for(rollback_queued.wait(), 5)
                self.assertFalse(writer.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
        finally:
            self.release.set()

        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(await self.repository.commit_batch(self.commit(
            SourceBatch(events=(event("next"),))
        )), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM incoming_events"), 1)

    async def test_replays_safely_when_cancellation_arrives_after_commit_is_queued(self) -> None:
        """Given queued COMMIT; When cancelled; Then drain it and permit idempotent replay."""
        loop = asyncio.get_running_loop()

        def pause_commit(sql: str) -> None:
            if sql == "COMMIT":
                loop.call_soon_threadsafe(self.entered.set)
                if not self.release.wait(5):
                    raise TimeoutError("test gate timed out")

        await self.connection.set_trace_callback(pause_commit)
        commit = self.commit(SourceBatch(events=(event(),),
                                        has_checkpoint=True, checkpoint="committed"))
        writer = asyncio.create_task(self.repository.commit_batch(commit))
        await asyncio.wait_for(self.entered.wait(), 5)
        rollback_queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            rollback_queued.set()
            await original()

        from unittest.mock import patch

        try:
            with patch.object(self.connection, "rollback", rollback):
                writer.cancel()
                await asyncio.wait_for(rollback_queued.wait(), 5)
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
        finally:
            self.release.set()

        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(await self.repository.commit_batch(commit), 0)
        self.assertEqual(await self.repository.get_checkpoint("feed"), "committed")
        self.assertEqual(self.scalar("SELECT count(*) FROM incoming_events"), 1)
