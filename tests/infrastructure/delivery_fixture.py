import sqlite3
from contextlib import AsyncExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import DeliveryIntent, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import (
    BatchCommit,
    CandidateQuery,
    ClaimQuery,
    DeliveryCandidate,
    DeliveryClaim,
)
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL


def intent(target: str = "first", client: str = "notices") -> DeliveryIntent:
    return DeliveryIntent(route_id="route", target_id=target, client_id=client,
                          destination={"url_env": "TELEGRAM_APPRISE_URL", "chat_id": target},
                          content=TextContent(text="rendered"))


class DeliveryFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        self.directory = self.stack.enter_context(TemporaryDirectory())
        self.repositories = await self.stack.enter_async_context(AsyncExitStack())
        self.path = Path(self.directory) / "delivery.db"
        self.settings = SqliteSettings(self.path)
        self.now = 1_800_000_000_123
        self.jitter = 1.0
        self.policy = DeliveryRetryPolicy()
        self.snapshot = parse_configuration(MINIMAL, builtin_registry(), ENVIRONMENT).snapshot
        await self.seed((intent(), intent("second")))
        self.repository = await self.open_repository()

    async def open_repository(self) -> DeliveryRepository:
        return await self.repositories.enter_async_context(open_delivery_inbox(
            self.settings, retry_policy=self.policy,
            clock=lambda: self.now, jitter=lambda: self.jitter,
        ))

    async def candidate(self, target: str = "first") -> DeliveryCandidate:
        candidates = await self.repository.list_due_candidates(CandidateQuery(self.now, 1000))
        return next(item for item in candidates if item.request.target_id == target)

    async def claim(self, target: str = "first") -> DeliveryClaim:
        candidate = await self.candidate(target)
        claim, = await self.repository.claim_due(ClaimQuery(
            self.now, 120_000, 1, (candidate.request.delivery_id,),
        ))
        return claim

    def state(self) -> tuple[tuple[tuple[str | int | None, ...], ...], ...]:
        return tuple(self.rows(f"SELECT * FROM {table} ORDER BY id") for table in (
            "deliveries", "delivery_attempts", "dead_letters", "incoming_events",
        ))

    async def seed(self, intents: tuple[DeliveryIntent, ...], identifier: str = "upstream") -> None:
        async with open_routing_inbox(
            self.settings, retry_policy=RoutingRetryPolicy(), clock=lambda: self.now,
        ) as routing:
            await routing.persist_snapshot(self.snapshot)
            commit: BatchCommit[DedupPolicy] = BatchCommit(
                "feed", SourceBatch(events=(SourceEvent(external_id=identifier,
                    content=TextContent(text="hello")),), has_checkpoint=True,
                    checkpoint={"page": 1}), self.snapshot.config_hash, ExternalIdDedup(),
            )
            await routing.commit_batch(commit)
            for message in await routing.list_due_events(self.now, 1000):
                await routing.complete_routing(message.id, intents)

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
