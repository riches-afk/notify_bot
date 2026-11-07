import sqlite3
from contextlib import AsyncExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.processor_registry import processor_registry
from relay_engine.application.routing import open_routing
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, RoutingSnapshot
from relay_engine.domain.models import SourceBatch, SourceEvent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.routing_fixture import historic_snapshot


class RoutingSqliteFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.path = Path(directory) / "routing.db"
        self.now = 1_800_000_000_000
        self.registry = processor_registry(discover=False)
        self.session = await self.stack.enter_async_context(
            open_routing(
                SqliteSettings(self.path), registry=self.registry,
                clock=lambda: self.now, jitter=lambda: 1.0,
            )
        )
        self.repository = self.session.repository
        self.worker = self.session.worker

    async def ingest(self, events: tuple[SourceEvent, ...], snapshot: RoutingSnapshot) -> None:
        await self.repository.persist_snapshot(snapshot)
        commit: BatchCommit[DedupPolicy] = BatchCommit(
            "feed", SourceBatch(events=events), snapshot.config_hash, ExternalIdDedup(),
        )
        await self.repository.commit_batch(commit)

    async def ingest_historic(self, events: tuple[SourceEvent, ...]) -> None:
        await self.ingest(events, historic_snapshot())

    def scalar(self, statement: str) -> str | int | None:
        with closing(sqlite3.connect(self.path)) as connection:
            row = connection.execute(statement).fetchone()
            assert row is not None
            value: str | int | None = row[0]
            return value

    def sql(self, statement: str) -> None:
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.executescript(statement)
