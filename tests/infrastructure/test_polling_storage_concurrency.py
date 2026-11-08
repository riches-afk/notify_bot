import asyncio
from unittest.mock import patch

from relay_engine.domain.models import SendResult, SourceBatch
from tests.infrastructure.delivery_fixture import intent
from tests.infrastructure.inbox_fixture import event
from tests.infrastructure.polling_storage_fixture import PollingStorageGateFixture


class PollingStorageConcurrencyTests(PollingStorageGateFixture):
    async def test_reads_one_statement_when_both_backlog_tables_have_work(self) -> None:
        """Given pending input and fanout; When counting; Then use one SELECT snapshot."""
        first, _second = await self.ingest("first", "second")
        await self.storage.inbox.complete_routing(first.id, (intent(), intent("second")))
        self.traces.clear()

        backlog = await self.storage.inbox.count_backlog()

        self.assertEqual(backlog, 3)
        statements = [sql for sql in self.traces if sql.lstrip().upper().startswith("SELECT")]
        self.assertEqual(len(statements), 1)

    async def test_waits_for_batch_when_count_arrives_mid_insert(self) -> None:
        """Given a blocked second insert; When counting; Then wait and count the entire batch."""
        self.sql("""CREATE TRIGGER pause_input BEFORE INSERT ON incoming_events
            WHEN NEW.external_id = 'pause' BEGIN SELECT test_polling_pause(); END;""")
        writer = asyncio.create_task(self.storage.inbox.commit_batch(self.commit(SourceBatch(
            events=(event("first"), event("pause")), has_checkpoint=True, checkpoint=2,
        ))))
        started = asyncio.Event()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            reader = asyncio.create_task(self.count_after_start(started))
            await asyncio.wait_for(started.wait(), 5)
            self.assertFalse(reader.done())
            self.assertEqual(self.rows("SELECT count(*) FROM incoming_events"), ((0,),))
        finally:
            self.release.set()
        await asyncio.wait_for(writer, 5)

        self.assertEqual(await asyncio.wait_for(reader, 5), 2)
        self.assert_count_after_commit()
        self.assertEqual(await self.storage.inbox.get_checkpoint("feed"), 2)

    async def test_waits_for_fanout_when_count_arrives_before_routed_update(self) -> None:
        """Given partial fanout in one transaction; When counting; Then never double-count input."""
        message, = await self.ingest("route")
        self.sql("""CREATE TRIGGER pause_target BEFORE INSERT ON deliveries
            WHEN NEW.target_id = 'second' BEGIN SELECT test_polling_pause(); END;""")
        self.traces.clear()
        writer = asyncio.create_task(self.storage.inbox.complete_routing(
            message.id, (intent(), intent("second")),
        ))
        started = asyncio.Event()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            reader = asyncio.create_task(self.count_after_start(started))
            await asyncio.wait_for(started.wait(), 5)
            self.assertFalse(reader.done())
        finally:
            self.release.set()
        await asyncio.wait_for(writer, 5)

        self.assertEqual(await asyncio.wait_for(reader, 5), 2)
        self.assert_count_after_commit()

    async def test_waits_for_delivery_when_success_update_is_uncommitted(self) -> None:
        """Given blocked delivery settlement; When counting through inbox; Then share its lock."""
        message, = await self.ingest("send")
        await self.storage.inbox.complete_routing(message.id, (intent(),))
        claim = await self.claim("first")
        self.sql("""CREATE TRIGGER pause_success BEFORE UPDATE ON deliveries
            WHEN NEW.status = 'succeeded' BEGIN SELECT test_polling_pause(); END;""")
        self.traces.clear()
        writer = asyncio.create_task(self.storage.deliveries.finish_success(claim, SendResult()))
        started = asyncio.Event()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            reader = asyncio.create_task(self.count_after_start(started))
            await asyncio.wait_for(started.wait(), 5)
            self.assertFalse(reader.done())
        finally:
            self.release.set()
        self.assertTrue(await asyncio.wait_for(writer, 5))

        self.assertEqual(await asyncio.wait_for(reader, 5), 0)
        self.assert_count_after_commit()

    async def test_drains_rollback_when_batch_is_cancelled_repeatedly_before_reopen(self) -> None:
        """Given blocked batch SQL; When cancelled twice; Then drain before count and reopen."""
        self.sql("""CREATE TRIGGER pause_input BEFORE INSERT ON incoming_events
            WHEN NEW.external_id = 'pause' BEGIN SELECT test_polling_pause(); END;""")
        writer = asyncio.create_task(self.storage.inbox.commit_batch(self.commit(SourceBatch(
            events=(event("first"), event("pause")), has_checkpoint=True, checkpoint="cancelled",
        ))))
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        try:
            await asyncio.wait_for(self.entered.wait(), 5)
            with patch.object(self.connection, "rollback", rollback):
                writer.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                writer.cancel()
                started = asyncio.Event()
                reader = asyncio.create_task(self.count_after_start(started))
                await asyncio.wait_for(started.wait(), 5)
                self.assertFalse(writer.done())
                self.assertFalse(reader.done())
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 5)
                self.assertEqual(await asyncio.wait_for(reader, 5), 0)
        finally:
            self.release.set()
        self.assertFalse(self.connection.in_transaction)
        await self.repositories.aclose()

        self.storage = await self.open_storage()

        self.assertEqual(await self.storage.inbox.count_backlog(), 0)
        self.assertIsNone(await self.storage.inbox.get_checkpoint("feed"))
