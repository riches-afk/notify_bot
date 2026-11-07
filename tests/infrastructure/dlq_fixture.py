import sqlite3
from contextlib import AsyncExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.dlq import RequeueRequest
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, RoutingSnapshot
from relay_engine.domain.models import DeliveryIntent, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_errors import RoutingFailure
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.unit.phase2_snapshot_fixture import PHASE2_CONFIG_HASH, PHASE2_RULES_JSON


class DlqFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.path = Path(directory) / "dlq.db"
        self.settings = SqliteSettings(self.path)
        self.now = 1_800_000_000_123
        self.snapshot = RoutingSnapshot(PHASE2_CONFIG_HASH, PHASE2_RULES_JSON)
        self.repository = await self.stack.enter_async_context(open_routing_inbox(
            self.settings, retry_policy=RoutingRetryPolicy(max_attempts=1),
            clock=lambda: self.now,
        ))
        await self.repository.persist_snapshot(self.snapshot)
        batch = SourceBatch(events=tuple(
            SourceEvent(external_id=identity, content=TextContent(text="private-payload"))
            for identity in ("route-origin", "delivery-origin")
        ), has_checkpoint=True, checkpoint={"page": 7})
        commit: BatchCommit[DedupPolicy] = BatchCommit(
            "feed", batch, self.snapshot.config_hash, ExternalIdDedup(),
        )
        await self.repository.commit_batch(commit)
        messages = await self.repository.list_due_events(self.now, 10)
        self.route_event, self.delivery_event = messages
        await self.repository.fail_routing(
            self.route_event.id, RoutingFailure("processor_failed"),
        )
        await self.repository.complete_routing(self.delivery_event.id, tuple(
            DeliveryIntent(route_id="route", target_id=target, client_id="persisted-client",
                           destination={"url_env": "MISSING_DESTINATION"},
                           content=TextContent(text="private-payload"))
            for target in ("failed", "sibling")
        ))
        self.sql("""UPDATE dead_letters SET id = 'routing-letter';
            UPDATE deliveries SET id = target_id, status = CASE target_id
                WHEN 'failed' THEN 'dead' ELSE 'succeeded' END,
                attempts = 6, lease_until_ms = 123, claim_token = 'private-claim',
                remote_message_id = 'private-remote', last_error_code = 'send_timeout',
                last_error_summary = 'private-error', completed_at_ms = 456;
            INSERT INTO dead_letters VALUES ('delivery-letter', 'delivery', 'failed',
                'send_timeout', 'private-error', 1800000000123, NULL, 0, 'open');""")
        self.routing_request = RequeueRequest(
            "routing-letter", "routing", self.route_event.id, self.snapshot.config_hash,
        )
        self.delivery_request = RequeueRequest(
            "delivery-letter", "delivery", "failed", self.snapshot.config_hash,
        )
        self.seed_attempts(6)

    def seed_attempts(self, count: int) -> None:
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.executemany("""INSERT INTO delivery_attempts
                (delivery_id, attempt_no, claim_token, started_at_ms, finished_at_ms,
                 outcome, error_code, error_summary)
                VALUES ('failed', ?, 'private-claim', 100, 101, 'unknown',
                        'send_timeout', 'private-response')""",
                                   ((number,) for number in range(1, count + 1)))

    def sql(self, statement: str) -> None:
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.executescript(statement)

    def rows(self, statement: str) -> tuple[tuple[str | int | None, ...], ...]:
        with closing(sqlite3.connect(self.path)) as connection:
            rows: list[tuple[str | int | None, ...]] = connection.execute(statement).fetchall()
            return tuple(rows)
