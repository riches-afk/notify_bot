import sqlite3
from contextlib import AsyncExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.repository import InboxRepository
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import DeliveryIntent, SourceBatch, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.infrastructure.inbox_fixture import event
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


def intent(target: str = "first", text: str = "rendered") -> DeliveryIntent:
    return DeliveryIntent(route_id="route", target_id=target, client_id="notify",
                          destination={"url_env": "NOTIFY_URL", "chat_id": target},
                          content=TextContent(text=text))


class RoutingFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        self.directory = self.stack.enter_context(TemporaryDirectory())
        self.repositories = await self.stack.enter_async_context(AsyncExitStack())
        self.path = Path(self.directory) / "routing.db"
        self.settings = SqliteSettings(self.path)
        self.now = 1_800_000_000_123
        self.jitter = 1.0
        self.policy = RoutingRetryPolicy()
        self.snapshot = parse_configuration(MINIMAL, builtin_registry(), ENVIRONMENT).snapshot
        self.repository: InboxRepository[DedupPolicy] = await self.open_repository()
        await self.repository.persist_snapshot(self.snapshot)
        batch = SourceBatch(events=(event(),), has_checkpoint=True, checkpoint={"page": 1})
        commit: BatchCommit[DedupPolicy] = BatchCommit(
            "feed", batch, self.snapshot.config_hash, ExternalIdDedup()
        )
        await self.repository.commit_batch(commit)
        self.message, = await self.repository.list_due_events(self.now, 10)

    async def open_repository(self) -> InboxRepository[DedupPolicy]:
        return await self.repositories.enter_async_context(open_routing_inbox(
            self.settings, retry_policy=self.policy,
            clock=lambda: self.now, jitter=lambda: self.jitter,
        ))

    def sql(self, statement: str) -> None:
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.executescript(statement)

    def rows(self, statement: str) -> tuple[tuple[str | int | None, ...], ...]:
        with closing(sqlite3.connect(self.path)) as connection:
            result: list[tuple[str | int | None, ...]] = connection.execute(statement).fetchall()
            return tuple(result)

    def scalar(self, statement: str) -> str | int | None:
        row, = self.rows(statement)
        value, = row
        return value
