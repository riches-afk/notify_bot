import asyncio
import sqlite3
import threading
from contextlib import AsyncExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.polling import PollingStorage
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import InboundMessage, SourceBatch
from relay_engine.domain.repository import BatchCommit, CandidateQuery, ClaimQuery, DeliveryClaim
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_delivery import _SqliteDelivery
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, _SqliteInbox
from relay_engine.infrastructure.sqlite_polling import open_polling_storage
from tests.infrastructure.inbox_fixture import event
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


class PollingStorageFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        self.directory = self.stack.enter_context(TemporaryDirectory())
        self.repositories = await self.stack.enter_async_context(AsyncExitStack())
        self.path = Path(self.directory) / "polling.db"
        self.settings = SqliteSettings(self.path)
        self.now = 1_800_000_000_123
        self.jitter = 1.0
        self.routing_policy = RoutingRetryPolicy(max_attempts=2, base_delay_seconds=7)
        self.delivery_policy = DeliveryRetryPolicy(max_attempts=3, base_delay_seconds=11)
        self.snapshot = parse_configuration(MINIMAL, builtin_registry(), ENVIRONMENT).snapshot
        self.storage = await self.open_storage()
        await self.storage.inbox.persist_snapshot(self.snapshot)

    async def open_storage(self) -> PollingStorage:
        return await self.repositories.enter_async_context(open_polling_storage(
            self.settings, routing_retry_policy=self.routing_policy,
            delivery_retry_policy=self.delivery_policy,
            clock=lambda: self.now, jitter=lambda: self.jitter,
        ))

    def commit(self, batch: SourceBatch) -> BatchCommit[DedupPolicy]:
        return BatchCommit("feed", batch, self.snapshot.config_hash, ExternalIdDedup())

    async def ingest(self, *identifiers: str) -> tuple[InboundMessage, ...]:
        await self.storage.inbox.commit_batch(self.commit(SourceBatch(
            events=tuple(event(identifier) for identifier in identifiers),
        )))
        return await self.storage.inbox.list_due_events(self.now, 1000)

    async def claim(self, target: str, *, lease_ms: int = 120_000) -> DeliveryClaim:
        candidates = await self.storage.deliveries.list_due_candidates(
            CandidateQuery(self.now, 1000),
        )
        candidate = next(item for item in candidates if item.request.target_id == target)
        claim, = await self.storage.deliveries.claim_due(ClaimQuery(
            self.now, lease_ms, 1, (candidate.request.delivery_id,),
        ))
        return claim

    def sql(self, statement: str) -> None:
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.executescript(statement)

    def rows(self, statement: str) -> tuple[tuple[str | int | None, ...], ...]:
        with closing(sqlite3.connect(self.path)) as connection:
            result: list[tuple[str | int | None, ...]] = connection.execute(statement).fetchall()
            return tuple(result)


class PollingStorageGateFixture(PollingStorageFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        assert isinstance(self.storage.inbox, _SqliteInbox)
        assert isinstance(self.storage.deliveries, _SqliteDelivery)
        self.session = self.storage.inbox._session
        self.assertIs(self.session, self.storage.deliveries._session)
        self.connection = self.session._connection
        self.entered = asyncio.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.loop = asyncio.get_running_loop()
        self.traces: list[str] = []

        def pause() -> int:
            self.loop.call_soon_threadsafe(self.entered.set)
            if not self.release.wait(5):
                raise TimeoutError("test polling SQL gate timed out")
            return 0

        await self.connection.create_function("test_polling_pause", 0, pause)
        await self.connection.set_trace_callback(self.traces.append)

    async def count_after_start(self, started: asyncio.Event) -> int:
        started.set()
        return await self.storage.inbox.count_backlog()

    def assert_count_after_commit(self) -> None:
        counts = [index for index, sql in enumerate(self.traces) if "COUNT(" in sql.upper()]
        self.assertEqual(len(counts), 1)
        self.assertGreater(counts[0], self.traces.index("COMMIT"))
