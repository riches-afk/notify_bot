import asyncio
import json
from unittest.mock import patch

from relay_engine.domain.models import SourceBatch
from relay_engine.domain.runtime_status import SourceStatus
from relay_engine.infrastructure.runtime_sidecar import read_runtime_snapshot
from tests.application.polling_fixture import LocalSource
from tests.application.runtime_clock_fixture import ManualClock
from tests.application.runtime_fixture import RuntimeFixture


class RuntimeMonitoringTests(RuntimeFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clock = ManualClock()
        self.runtime._settings = self.clock.settings()

    async def tick(self) -> None:
        interval = await asyncio.wait_for(self.clock.heartbeats.get(), 5)
        self.clock.advance(interval)
        following = await asyncio.wait_for(self.clock.heartbeats.get(), 5)
        self.clock.heartbeats.put_nowait(following)

    async def test_samples_freshness_on_loop_when_heartbeat_interval_elapses(self) -> None:
        """Given idle daemon; When five seconds elapse; Then publish newly sampled loop clocks."""
        running = await self.start_runtime()
        try:
            first = await asyncio.wait_for(self.clock.heartbeats.get(), 5)
            before = await read_runtime_snapshot(self.path)
            assert before is not None
            self.clock.advance(first)
            await asyncio.wait_for(self.clock.heartbeats.get(), 5)

            after = await read_runtime_snapshot(self.path)
            assert after is not None
            self.assertEqual(after.sampled_at_ms - before.sampled_at_ms, 5000)
            self.assertEqual(after.sampled_boottime_ns - before.sampled_boottime_ns,
                             5_000_000_000)
            self.assertEqual(after.phase, "running")
            self.assertEqual(after.telemetry.sources, (SourceStatus("feed", None),))
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)

    async def test_counts_real_acks_when_empty_and_duplicate_polls_succeed(self) -> None:
        """Given real polling; When duplicate and empty batches commit; Then update actual acks."""
        running = await self.start_runtime()
        try:
            await self.scheduler.jobs[0].operation()
            await self.scheduler.jobs[0].operation()

            async def empty(source: LocalSource, checkpoint: str | None) -> SourceBatch:
                return SourceBatch(events=(), has_checkpoint=True, checkpoint="empty")

            with patch.object(LocalSource, "fetch", empty):
                await self.scheduler.jobs[0].operation()
            await self.tick()
            snapshot = await read_runtime_snapshot(self.path)
            assert snapshot is not None
            commits = next(item for item in snapshot.telemetry.operations
                           if item.operation == "commit_batch")
            self.assertEqual((commits.calls, commits.affected), (3, 1))
            self.assertEqual(snapshot.telemetry.sources,
                             (SourceStatus("feed", self.clock.now - 5000),))
            assert self.session is not None
            self.assertEqual(await self.session.repository.get_checkpoint("feed"), "empty")
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)

    async def test_emits_plain_aggregates_when_sixty_seconds_elapse(self) -> None:
        """Given accumulated outcomes; When metrics are due; Then write accepted fixed JSON keys."""
        running = await self.start_runtime()
        try:
            await self.scheduler.jobs[0].operation()
            for _ in range(12):
                await self.tick()
            metrics = [json.loads(line)["counts"] for line in self.log.getvalue().splitlines()
                       if json.loads(line)["component"] == "metrics"]
            self.assertEqual(len(metrics), 1)
            self.assertEqual(metrics[0]["inbound_inserted_total"], 1)
            self.assertEqual(metrics[0]["source_fetch_success_total"], 1)
            self.assertEqual(metrics[0]["logging_failures_total"], 0)
            self.assertIn("inbound_pending", metrics[0])
            self.assertIn("delivery_backlog", metrics[0])
            self.assertNotIn("delivery_latency_seconds", metrics[0])
            self.assertNotIn("route_dead_total", metrics[0])
            self.assertFalse(any("{" in name for name in metrics[0]))
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)

    async def test_publishes_stopping_when_pipeline_cleanup_has_a_physical_tail(self) -> None:
        """Given held pipeline cleanup; When stopped; Then stop advertising running before drain."""
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.scheduler.aclose

        async def close() -> None:
            entered.set()
            await release.wait()
            await original()

        with patch.object(self.scheduler, "aclose", close):
            running = await self.start_runtime()
            await asyncio.wait_for(self.clock.heartbeats.get(), 5)

            self.runtime.stop()
            await asyncio.wait_for(entered.wait(), 5)
            try:
                await asyncio.wait_for(self.clock.heartbeats.get(), 5)
                snapshot = await read_runtime_snapshot(self.path)
                assert snapshot is not None
                self.assertEqual(snapshot.phase, "stopping")
                self.assertFalse(running.done())
            finally:
                release.set()
                await asyncio.wait_for(running, 5)
