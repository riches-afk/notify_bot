import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.streaming import StreamPolicy
from tests.application.ws_supervisor_fixture import (
    StreamIterator,
    StreamSource,
    WsSupervisorFixture,
    batch,
)


class WsSupervisorIngestionTests(WsSupervisorFixture):
    async def test_commits_before_advance_when_stream_delivers_sequential_batches(self) -> None:
        """Given a gated durable commit; When streaming; Then no next advance precedes commit."""
        entered = asyncio.Event()
        release = asyncio.Event()
        original = self.inbox.commit_batch
        self.iterator.steps = [batch("first"), batch("second")]

        async def commit(value: BatchCommit[DedupPolicy]) -> int:
            entered.set()
            await release.wait()
            return await original(value)

        supervisor = self.supervisor()
        with patch.object(self.inbox, "commit_batch", commit):
            running = self.start(supervisor)
            try:
                await asyncio.wait_for(entered.wait(), 5)

                self.assertEqual(self.iterator.calls, 1)
                self.assertEqual(self.notifications, [])
                self.assertEqual(self.reports.items, [])
                supervisor.stop()
                self.assertFalse(running.done())
            finally:
                release.set()
                await asyncio.wait_for(running, 5)
        self.assertEqual(self.notifications, ["committed"])
        self.assertEqual(len(await self.inbox.list_due_events(self.now, 10)), 1)
        self.assertTrue(self.iterator.closed)
        self.assertFalse(self.source.closed)

    async def test_reads_durable_checkpoint_when_reconnecting_a_replay_source(self) -> None:
        """Given a replay stream and duplicate; When reconnecting; Then use persisted progress."""
        first = StreamIterator(batch(checkpoint="after"), StopAsyncIteration())
        second = StreamIterator(batch(checkpoint="last"))
        self.source = StreamSource(first, second)
        binding = replace(self.binding, policy=StreamPolicy("checkpoint"))
        supervisor = self.supervisor(binding=binding)
        self.wait.on_wait = lambda: True
        running = self.start(supervisor)

        await asyncio.wait_for(second.idle.wait(), 5)
        supervisor.stop()
        await asyncio.wait_for(running, 5)

        self.assertEqual(self.source.checkpoints, [None, "after"])
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "last")
        self.assertEqual(len(await self.inbox.list_due_events(self.now, 10)), 1)
        self.assertEqual(self.notifications, ["committed", "committed"])

    async def test_preserves_checkpoint_presence_when_custom_stream_yields_null(self) -> None:
        """Given old progress; When absent then null checkpoints commit; Then distinguish both."""
        await self.seed_checkpoint("before")
        binding = replace(self.binding, policy=StreamPolicy("checkpoint"))
        self.iterator.steps = [SourceBatch(events=()),
                               SourceBatch(events=(), has_checkpoint=True, checkpoint=None)]
        observed: list[str | None] = []
        original = self.inbox.commit_batch

        async def commit(value: BatchCommit[DedupPolicy]) -> int:
            result = await original(value)
            checkpoint = await self.inbox.get_checkpoint("feed")
            assert checkpoint is None or isinstance(checkpoint, str)
            observed.append(checkpoint)
            return result

        with patch.object(self.inbox, "commit_batch", commit):
            supervisor = self.supervisor(binding=binding)
            running = self.start(supervisor)

            await asyncio.wait_for(self.iterator.idle.wait(), 5)
            supervisor.stop()
            await asyncio.wait_for(running, 5)

        self.assertEqual(observed, ["before", None])
        self.assertEqual(self.notifications, ["committed", "committed"])
