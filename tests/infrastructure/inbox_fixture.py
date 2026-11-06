from contextlib import AsyncExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.repository import DurableInboxRepository
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, open_inbox
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


def event(identifier: str = "upstream") -> SourceEvent:
    return SourceEvent(external_id=identifier, content=TextContent(text="hello"))


class InboxFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        self.directory = self.stack.enter_context(TemporaryDirectory())
        self.path = Path(self.directory) / "inbox.db"
        self.now = 1_800_000_000_123
        self.settings = SqliteSettings(self.path)
        self.snapshot = parse_configuration(MINIMAL, builtin_registry(), ENVIRONMENT).snapshot
        self.repository: DurableInboxRepository[DedupPolicy] = await self.stack.enter_async_context(
            open_inbox(self.settings, clock=lambda: self.now)
        )
        await self.repository.persist_snapshot(self.snapshot)

    def commit(
        self, batch: SourceBatch, source_id: str = "feed"
    ) -> BatchCommit[DedupPolicy]:
        return BatchCommit(source_id, batch, self.snapshot.config_hash, ExternalIdDedup())

    def sql(self, statement: str) -> None:
        import sqlite3

        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.executescript(statement)

    def scalar(self, statement: str) -> str | int | None:
        import sqlite3

        with closing(sqlite3.connect(self.path)) as connection:
            row = connection.execute(statement).fetchone()
            assert row is not None
            result: str | int | None = row[0]
            return result
