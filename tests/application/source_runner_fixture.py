import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.source_runner import SourceRunner
from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.repository import InboxRepository
from relay_engine.contracts.source import PollingSource
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, RoutingSnapshot
from relay_engine.domain.models import (
    DeliveryIntent,
    InboundMessage,
    JsonValue,
    SourceBatch,
    SourceEvent,
    TextContent,
)
from relay_engine.domain.polling import PollBinding, SourceError
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_errors import RoutingFailure
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.application.routing_fixture import historic_snapshot


async def turn() -> None:
    barrier = asyncio.Event()
    asyncio.get_running_loop().call_soon(barrier.set)
    await barrier.wait()


class BatchSource:
    def __init__(self) -> None:
        self.batch = SourceBatch(
            events=(SourceEvent(external_id="item", content=TextContent(text="message")),),
            has_checkpoint=True, checkpoint={"page": 1},
        )
        self.checkpoints: list[JsonValue] = []
        self.error: SourceError | RuntimeError | TimeoutError | ValueConstraintError | None = None
        self.closed = False

    async def fetch(self, checkpoint: JsonValue) -> SourceBatch:
        self.checkpoints.append(checkpoint)
        if self.error is not None:
            raise self.error
        return self.batch

    async def aclose(self) -> None:
        self.closed = True


class DrainingSource(BatchSource):
    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.cancel_requested = asyncio.Event()
        self.release = asyncio.Event()
        self.late_error: RuntimeError | TimeoutError | None = None
        self.cancellations = 0

    async def fetch(self, checkpoint: JsonValue) -> SourceBatch:
        self.checkpoints.append(checkpoint)
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancellations += 1
            self.cancel_requested.set()
            await self.release.wait()
        if self.late_error is not None:
            raise self.late_error
        return self.batch


class Reports:
    def __init__(self) -> None:
        self.items: list[PollingReport] = []

    def emit(self, report: PollingReport) -> None:
        self.items.append(report)


class ControlledPollingInbox:
    """Use real SQLite for every durable port, with a controlled backlog-count seam."""

    def __init__(self, inbox: InboxRepository[DedupPolicy]) -> None:
        self.inbox = inbox
        self.backlog = 0
        self.calls: list[str] = []
        self.commits: list[BatchCommit[DedupPolicy]] = []
        self.results: list[int] = []

    async def count_backlog(self) -> int:
        self.calls.append("backlog")
        return self.backlog

    async def get_checkpoint(self, source_id: str) -> JsonValue:
        self.calls.append("checkpoint")
        return await self.inbox.get_checkpoint(source_id)

    async def commit_batch(self, commit: BatchCommit[DedupPolicy]) -> int:
        self.calls.append("commit")
        self.commits.append(commit)
        result = await self.inbox.commit_batch(commit)
        self.results.append(result)
        return result

    async def list_due_events(self, now_ms: int, limit: int) -> tuple[InboundMessage, ...]:
        return await self.inbox.list_due_events(now_ms, limit)

    async def persist_snapshot(self, snapshot: RoutingSnapshot) -> None:
        await self.inbox.persist_snapshot(snapshot)

    async def load_snapshot(self, config_hash: str) -> RoutingSnapshot | None:
        return await self.inbox.load_snapshot(config_hash)

    async def backup(self, destination: Path) -> None:
        await self.inbox.backup(destination)

    async def complete_routing(self, event_id: str, intents: tuple[DeliveryIntent, ...]) -> None:
        await self.inbox.complete_routing(event_id, intents)

    async def fail_routing(self, event_id: str, failure: RoutingFailure) -> None:
        await self.inbox.fail_routing(event_id, failure)

    async def read_snapshot_for_routing(self, config_hash: str) -> RoutingSnapshot | None:
        return await self.inbox.read_snapshot_for_routing(config_hash)


class SourceRunnerFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.path = Path(directory) / "source-runner.db"
        self.now = 1_800_000_000_123
        self.inbox = await self.stack.enter_async_context(open_routing_inbox(
            SqliteSettings(self.path), retry_policy=RoutingRetryPolicy(),
            clock=lambda: self.now,
        ))
        self.snapshot = historic_snapshot()
        await self.inbox.persist_snapshot(self.snapshot)
        self.repository = ControlledPollingInbox(self.inbox)
        self.source = BatchSource()
        self.binding = PollBinding("feed", self.snapshot.config_hash, ExternalIdDedup())
        self.reports = Reports()
        self.notifications: list[str] = []

    def runner(
        self, source: PollingSource | None = None, binding: PollBinding | None = None,
    ) -> SourceRunner:
        return SourceRunner(
            source or self.source, self.repository, binding or self.binding,
            backlog_soft_limit=10, backlog_hard_limit=20,
            on_committed=lambda: self.notifications.append("committed"), reporter=self.reports,
        )

    async def seed_checkpoint(self, checkpoint: JsonValue) -> None:
        await self.inbox.commit_batch(BatchCommit(
            self.binding.source_id, SourceBatch(events=(), has_checkpoint=True,
                                               checkpoint=checkpoint),
            self.binding.config_hash, self.binding.dedup_policy,
        ))
