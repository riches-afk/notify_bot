import asyncio
from importlib.resources import files

from relay_engine.contracts.polling import PollingStorage
from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.repository import CandidateQuery, ClaimQuery
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from relay_engine.infrastructure.sqlite_inbox import open_inbox
from relay_engine.infrastructure.sqlite_polling import open_polling_storage
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.infrastructure.delivery_fixture import intent
from tests.infrastructure.inbox_fixture import event
from tests.infrastructure.polling_storage_fixture import PollingStorageFixture


class PollingStorageLifecycleTests(PollingStorageFixture):
    async def test_preserves_work_when_polling_context_is_cancelled_and_reopened(self) -> None:
        """Given durable fanout and a lease; When its context cancels; Then reopen the work."""
        await self.repositories.aclose()
        entered = asyncio.Event()
        held: list[PollingStorage] = []

        async def own_storage() -> None:
            async with open_polling_storage(
                self.settings, routing_retry_policy=self.routing_policy,
                delivery_retry_policy=self.delivery_policy,
                clock=lambda: self.now, jitter=lambda: self.jitter,
            ) as storage:
                held.append(storage)
                await storage.inbox.commit_batch(self.commit(SourceBatch(
                    events=(event("saved"),), has_checkpoint=True, checkpoint="durable",
                )))
                message, = await storage.inbox.list_due_events(self.now, 10)
                await storage.inbox.complete_routing(message.id, (intent(), intent("second")))
                await storage.deliveries.claim_due(ClaimQuery(self.now, 120_000, 1))
                entered.set()
                await asyncio.Event().wait()

        owner = asyncio.create_task(own_storage())
        await asyncio.wait_for(entered.wait(), 5)

        owner.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(owner, 5)

        closed, = held
        with self.assertRaises(StorageError) as inbox_error:
            await closed.inbox.count_backlog()
        with self.assertRaises(StorageError) as delivery_error:
            await closed.deliveries.list_due_candidates(CandidateQuery(self.now, 10))
        self.assertEqual((inbox_error.exception.category, delivery_error.exception.category),
                         ("closed", "closed"))
        self.storage = await self.open_storage()
        self.assertEqual(await self.storage.inbox.count_backlog(), 2)
        self.assertEqual(await self.storage.inbox.get_checkpoint("feed"), "durable")
        self.assertEqual(self.rows("SELECT status FROM deliveries ORDER BY status"),
                         (("pending",), ("sending",)))

    async def test_hides_sqlite_when_public_polling_ports_are_returned(self) -> None:
        """Given polling ports; When inspecting public capabilities; Then expose no driver."""
        for port in (self.storage, self.storage.inbox, self.storage.deliveries):
            with self.subTest(port=type(port).__name__):
                public = {name for name in dir(port) if not name.startswith("_")}

                self.assertTrue(public.isdisjoint({
                    "connection", "session", "execute", "transaction", "read", "database",
                }))
        self.assertFalse(hasattr(self.storage.inbox, "claim_due"))
        self.assertFalse(hasattr(self.storage.deliveries, "commit_batch"))

    async def test_keeps_old_ports_and_schema_when_polling_reopens_existing_database(self) -> None:
        """Given a delivery retry; When polling reopens; Then preserve schema and old ports."""
        message, = await self.ingest("saved")
        await self.storage.inbox.complete_routing(message.id, (intent(),))
        await self.storage.deliveries.finish_failure(
            await self.claim("first"), SendError("transient"),
        )
        await self.repositories.aclose()
        migration = files("relay_engine.infrastructure.migrations").joinpath("0001_initial.sql")
        original_bytes = migration.read_bytes()
        schema = self.rows("SELECT type, name, sql FROM sqlite_master ORDER BY type, name")
        versions = self.rows("SELECT * FROM schema_migrations")
        deliveries = self.rows("SELECT * FROM deliveries")
        self.now += 99_000

        self.storage = await self.open_storage()

        self.assertEqual(await self.storage.inbox.count_backlog(), 1)
        self.assertEqual(self.rows("SELECT type, name, sql FROM sqlite_master ORDER BY type, name"),
                         schema)
        self.assertEqual(self.rows("SELECT * FROM schema_migrations"), versions)
        self.assertEqual(self.rows("SELECT * FROM deliveries"), deliveries)
        self.assertEqual(migration.read_bytes(), original_bytes)
        async with open_inbox(self.settings) as durable:
            self.assertFalse(hasattr(durable, "count_backlog"))
            self.assertFalse(hasattr(durable, "complete_routing"))
            self.assertFalse(hasattr(durable, "claim_due"))
            self.assertEqual(await durable.load_snapshot(self.snapshot.config_hash), self.snapshot)
        async with open_routing_inbox(self.settings, retry_policy=self.routing_policy) as routing:
            self.assertFalse(hasattr(routing, "count_backlog"))
            self.assertFalse(hasattr(routing, "claim_due"))
            self.assertEqual(await routing.list_due_events(self.now, 10), ())
        async with open_delivery_inbox(self.settings) as delivery:
            self.assertFalse(hasattr(delivery, "count_backlog"))
            self.assertFalse(hasattr(delivery, "commit_batch"))
            candidates = await delivery.list_due_candidates(CandidateQuery(self.now, 10))
            self.assertEqual(len(candidates), 1)
