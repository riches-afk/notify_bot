import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.source_runner import SourceRunner
from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.inbox import ContentWindowDedup, DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from tests.application.source_runner_fixture import SourceRunnerFixture, turn


class SourceRunnerCycleTests(SourceRunnerFixture):
    async def test_constructs_without_work_when_no_cycle_is_requested(self) -> None:
        """Given idle ports; When constructed; Then no task, fetch or repository work starts."""
        before = asyncio.all_tasks()

        self.runner()

        self.assertEqual(asyncio.all_tasks(), before)
        self.assertEqual(self.repository.calls, [])
        self.assertEqual(self.source.checkpoints, [])

    async def test_reads_persisted_checkpoint_when_each_cycle_is_admitted(self) -> None:
        """Given a changed durable cursor; When polling again; Then fetch sees persisted state."""
        runner = self.runner()
        await runner.run_once()
        await self.seed_checkpoint({"page": 9})

        await runner.run_once()

        self.assertEqual(self.source.checkpoints, [None, {"page": 9}])
        self.assertEqual(self.repository.calls,
                         ["backlog", "checkpoint", "commit"] * 2)

    async def test_commits_atomically_when_a_batch_uses_either_explicit_policy(self) -> None:
        """Given either dedup policy; When polling; Then event and checkpoint persist together."""
        policies: tuple[DedupPolicy, ...] = (ExternalIdDedup(), ContentWindowDedup(60))
        for index, policy in enumerate(policies):
            with self.subTest(policy=policy):
                binding = replace(self.binding, source_id=f"source-{index}", dedup_policy=policy)

                await self.runner(binding=binding).run_once()

                self.assertEqual(await self.inbox.get_checkpoint(binding.source_id), {"page": 1})
                commit = self.repository.commits[-1]
                self.assertEqual((commit.source_id, commit.config_hash, commit.dedup_policy),
                                 (binding.source_id, binding.config_hash, policy))
        events = await self.inbox.list_due_events(self.now, 10)
        self.assertEqual({event.source_id for event in events}, {"source-0", "source-1"})

    async def test_advances_cursor_when_all_events_are_duplicates(self) -> None:
        """Given an already ingested ID; When replayed with a new cursor; Then commit still wins."""
        runner = self.runner()
        await runner.run_once()
        self.source.batch = self.source.batch.model_copy(update={"checkpoint": {"page": 2}})

        await runner.run_once()

        self.assertEqual(self.repository.results, [1, 0])
        self.assertEqual(await self.inbox.get_checkpoint("feed"), {"page": 2})
        self.assertEqual(len(await self.inbox.list_due_events(self.now, 10)), 1)
        self.assertEqual(self.notifications, ["committed", "committed"])
        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_ok")] * 2)

    async def test_preserves_cursor_when_empty_batch_has_no_update(self) -> None:
        """Given a durable cursor; When an empty no-update batch arrives; Then it stays intact."""
        await self.seed_checkpoint({"page": 3})
        self.source.batch = SourceBatch(events=())

        await self.runner().run_once()

        self.assertEqual(await self.inbox.get_checkpoint("feed"), {"page": 3})
        self.assertEqual(self.repository.results, [0])
        self.assertEqual(self.notifications, ["committed"])

    async def test_stores_null_when_empty_batch_explicitly_updates_checkpoint(self) -> None:
        """Given a durable cursor; When an empty batch explicitly clears it; Then JSON null wins."""
        await self.seed_checkpoint({"page": 3})
        self.source.batch = SourceBatch(events=(), has_checkpoint=True, checkpoint=None)

        await self.runner().run_once()

        self.assertIsNone(await self.inbox.get_checkpoint("feed"))
        self.assertEqual(self.repository.results, [0])
        self.assertEqual(self.notifications, ["committed"])

    async def test_notifies_after_durable_success_when_commit_returns(self) -> None:
        """Given a real SQLite commit; When the callback runs; Then durable output is observable."""
        observed: list[int] = []

        def notified() -> None:
            with closing(sqlite3.connect(self.path)) as connection:
                row = connection.execute("SELECT count(*) FROM incoming_events").fetchone()
                assert row is not None
                observed.append(row[0])

        runner = SourceRunner(
            self.source, self.repository, self.binding,
            backlog_soft_limit=10, backlog_hard_limit=20,
            on_committed=notified, reporter=self.reports,
        )

        await runner.run_once()

        self.assertEqual(observed, [1])

    async def test_recovers_after_rejected_batch_when_external_id_is_missing(self) -> None:
        """Given invalid ID-based input; When rejected; Then neither cursor nor events advance."""
        await self.seed_checkpoint("before")
        self.source.batch = SourceBatch(
            events=(SourceEvent(content=TextContent(text="untrusted")),),
            has_checkpoint=True, checkpoint="after",
        )
        runner = self.runner()

        await runner.run_once()

        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(await self.inbox.list_due_events(self.now, 10), ())
        self.assertEqual(self.notifications, [])
        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_failed", "mapping")])
        self.source.batch = SourceBatch(events=(), has_checkpoint=True, checkpoint="recovered")
        await runner.run_once()
        self.assertEqual(await self.inbox.get_checkpoint("feed"), "recovered")

    async def test_skips_new_cycles_when_stopped_without_closing_the_source(self) -> None:
        """Given an idle runner; When stopped; Then ticks do nothing and lifetime stays outer."""
        runner = self.runner()
        runner.stop()

        await runner.run_once()

        self.assertEqual(self.repository.calls, [])
        self.assertFalse(self.source.closed)

    async def test_does_not_apply_fetch_deadline_when_commit_is_still_active(self) -> None:
        """Given a finished fetch; When commit blocks; Then the fetch deadline cannot cancel SQL."""
        entered = asyncio.Event()
        release = asyncio.Event()
        original = self.repository.commit_batch
        loop = asyncio.get_running_loop()
        clock = loop.time

        async def blocked(commit: BatchCommit[DedupPolicy]) -> int:
            entered.set()
            await release.wait()
            return await original(commit)

        with patch.object(self.repository, "commit_batch", blocked):
            running = asyncio.create_task(self.runner().run_once())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                with (
                    patch.object(loop, "slow_callback_duration", float("inf")),
                    patch.object(loop, "time", lambda: clock() + 60),
                ):
                    await turn()
                    await turn()
                    self.assertFalse(running.done())
            finally:
                release.set()
                await asyncio.wait_for(running, 5)
        self.assertEqual(await self.inbox.get_checkpoint("feed"), {"page": 1})
