import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import assert_never
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.ws_supervisor import WebSocketSupervisor
from relay_engine.contracts.polling import PollingRepository
from relay_engine.contracts.source import StreamingSource
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonValue, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.domain.streaming import StreamBinding
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_polling import open_polling_storage
from tests.application.routing_fixture import historic_snapshot


def batch(identity: str = "item", *, checkpoint: JsonValue = None) -> SourceBatch:
    return SourceBatch(
        events=(SourceEvent(external_id=identity, content=TextContent(text="message")),),
        has_checkpoint=checkpoint is not None, checkpoint=checkpoint,
    )


class StreamIterator:
    def __init__(
        self, *steps: SourceBatch | SourceError | RuntimeError | StopAsyncIteration,
    ) -> None:
        self.steps = list(steps)
        self.calls = 0
        self.active = 0
        self.idle = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.close_entered = asyncio.Event()
        self.close_release = asyncio.Event()
        self.close_release.set()
        self.close_calls = 0
        self.cancellations = 0
        self.drain = False
        self.closed = False
        self.close_error: RuntimeError | SourceError | None = None
        self.late_error: RuntimeError | None = None
        self.on_batch: Callable[[], None] = lambda: None

    def __aiter__(self) -> "StreamIterator":
        return self

    async def __anext__(self) -> SourceBatch:
        self.calls += 1
        self.active += 1
        try:
            if self.steps:
                step = self.steps.pop(0)
                match step:
                    case SourceBatch():
                        self.on_batch()
                        return step
                    case SourceError() | RuntimeError() | StopAsyncIteration():
                        raise step
                    case unreachable:
                        assert_never(unreachable)
            self.idle.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancellations += 1
                self.cancelled.set()
                if self.drain:
                    await self.release.wait()
                    if self.late_error is not None:
                        raise self.late_error from None
                raise
            raise StopAsyncIteration
        finally:
            self.active -= 1

    async def aclose(self) -> None:
        assert self.active == 0
        self.close_calls += 1
        self.close_entered.set()
        await self.close_release.wait()
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class StreamSource:
    def __init__(self, *attempts: StreamIterator) -> None:
        self.attempts = list(attempts) or [StreamIterator()]
        self.checkpoints: list[JsonValue] = []
        self.opened: list[StreamIterator] = []
        self.closed = False

    def stream(self, checkpoint: JsonValue) -> StreamIterator:
        assert all(iterator.closed for iterator in self.opened)
        self.checkpoints.append(checkpoint)
        iterator = self.attempts.pop(0) if self.attempts else StreamIterator(StopAsyncIteration())
        self.opened.append(iterator)
        return iterator

    async def aclose(self) -> None:
        self.closed = True


class StreamReports:
    def __init__(self) -> None:
        self.items: list[StreamReport] = []
        self.on_emit: Callable[[StreamReport], None] = lambda report: None

    def emit(self, report: StreamReport) -> None:
        self.items.append(report)
        self.on_emit(report)


class StreamWait:
    def __init__(self) -> None:
        self.delays: list[float] = []
        self.entered = asyncio.Event()
        self.on_wait: Callable[[], bool] = lambda: False

    async def __call__(self, seconds: float, stopped: asyncio.Event) -> None:
        self.delays.append(seconds)
        self.entered.set()
        if not self.on_wait():
            await stopped.wait()


class WsSupervisorFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.path = Path(directory) / "stream.db"
        self.now = 1_800_000_000_123
        self.storage = await self.stack.enter_async_context(open_polling_storage(
            SqliteSettings(self.path), routing_retry_policy=RoutingRetryPolicy(),
            delivery_retry_policy=DeliveryRetryPolicy(), clock=lambda: self.now,
        ))
        self.inbox = self.storage.inbox
        self.snapshot = historic_snapshot()
        await self.inbox.persist_snapshot(self.snapshot)
        self.binding = StreamBinding("feed", self.snapshot.config_hash, ExternalIdDedup())
        self.iterator = StreamIterator(batch())
        self.source = StreamSource(self.iterator)
        self.reports = StreamReports()
        self.wait = StreamWait()
        self.notifications: list[str] = []
        self.roots: list[asyncio.Task[None]] = []
        self.supervisors: list[WebSocketSupervisor] = []
        self.addAsyncCleanup(self.drain)

    def supervisor(
        self, source: StreamingSource | None = None, *, binding: StreamBinding | None = None,
        repository: PollingRepository[DedupPolicy] | None = None,
        jitter: Callable[[], float] = lambda: 1.0, native_wait: bool = False,
    ) -> WebSocketSupervisor:
        supervisor = WebSocketSupervisor(
            source or self.source, repository or self.inbox, binding or self.binding,
            backlog_soft_limit=10, backlog_hard_limit=20, on_committed=self.notify,
            reporter=self.reports, jitter=jitter, wait=None if native_wait else self.wait,
        )
        self.supervisors.append(supervisor)
        return supervisor

    def notify(self) -> None:
        self.notifications.append("committed")

    def stop_after_result(self, supervisor: WebSocketSupervisor) -> None:
        def stop() -> None:
            asyncio.get_running_loop().call_soon(supervisor.stop)

        self.iterator.on_batch = stop

    def start(self, supervisor: WebSocketSupervisor) -> asyncio.Task[None]:
        root = asyncio.create_task(supervisor.run())
        self.roots.append(root)
        return root

    async def drain(self) -> None:
        for supervisor in self.supervisors:
            supervisor.stop()
        for iterator in self.source.opened:
            iterator.release.set()
            iterator.close_release.set()
        await asyncio.gather(*self.roots, return_exceptions=True)

    async def seed_checkpoint(self, checkpoint: JsonValue) -> None:
        await self.inbox.commit_batch(BatchCommit(
            self.binding.source_id, SourceBatch(events=(), has_checkpoint=True,
                                               checkpoint=checkpoint),
            self.binding.config_hash, self.binding.dedup_policy,
        ))

    def commit(self, value: SourceBatch) -> BatchCommit[DedupPolicy]:
        return BatchCommit(self.binding.source_id, value, self.binding.config_hash,
                           self.binding.dedup_policy)
