import asyncio
from pathlib import Path
from unittest.mock import patch

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.application.observed_inbox import ObservedPollingRepository
from relay_engine.application.source_runner import SourceRunner
from relay_engine.contracts.polling import PollingRepository
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup, StorageError
from relay_engine.domain.models import SourceBatch, SourceEvent, TextContent
from relay_engine.domain.polling import PollBinding
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_errors import RoutingFailure
from relay_engine.domain.runtime_status import OperationCount, RepositoryOutcome, SourceStatus
from tests.application.polling_fixture import PollingFixture


class ObservedInboxTests(PollingFixture):
    async def test_observes_insert_duplicate_and_empty_when_real_commits_return(self) -> None:
        """Given durable storage; When batches return; Then distinguish offered and inserted."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 70)
        async with self.scope() as session:
            repository: PollingRepository[DedupPolicy] = ObservedPollingRepository(
                session.repository, telemetry,
            )
            source = self.sources.sources[0]
            first = await source.fetch(None)
            empty = SourceBatch(events=(), has_checkpoint=True, checkpoint="empty")

            inserted = [await repository.commit_batch(BatchCommit(
                "feed", batch, self.parsed.snapshot.config_hash, ExternalIdDedup(),
            )) for batch in (first, first, empty)]

            self.assertEqual(inserted, [1, 0, 0])
            self.assertEqual(await repository.get_checkpoint("feed"), "empty")
            self.assertEqual(telemetry.drain_records(), (
                RepositoryOutcome("commit_batch", 1, source_id="feed", offered=1),
                RepositoryOutcome("commit_batch", 0, source_id="feed", offered=1),
                RepositoryOutcome("commit_batch", 0, source_id="feed", offered=0),
            ))

    async def test_forwards_reads_backup_and_routing_when_the_old_ports_are_used(self) -> None:
        """Given a wrapped inbox; When using old methods; Then preserve data and ack metadata."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        async with self.scope() as session:
            repository = ObservedPollingRepository(session.repository, telemetry)
            await repository.persist_snapshot(self.parsed.snapshot)
            self.assertEqual(await repository.load_snapshot(self.parsed.snapshot.config_hash),
                             self.parsed.snapshot)
            self.assertEqual(await repository.read_snapshot_for_routing(
                self.parsed.snapshot.config_hash), self.parsed.snapshot)
            await repository.commit_batch(BatchCommit(
                "feed", SourceBatch(events=tuple(SourceEvent(
                    external_id=str(index), content=TextContent(text="private-payload"),
                ) for index in range(2))), self.parsed.snapshot.config_hash, ExternalIdDedup(),
            ))
            events = await repository.list_due_events(10**15, 10)
            telemetry.drain_records()

            await repository.complete_routing(events[0].id, ())
            await repository.fail_routing(events[1].id, RoutingFailure("processor_failed"))
            backup = Path(self.directory.name) / "backup.db"
            await repository.backup(backup)

            self.assertTrue(backup.is_file())
            self.assertEqual(await repository.count_backlog(), 1)
            self.assertEqual(telemetry.drain_records(), (
                RepositoryOutcome("complete_routing", 1, event_id=events[0].id),
                RepositoryOutcome("fail_routing", 1, event_id=events[1].id,
                                  error_code="processor_failed"),
            ))

    async def test_counts_no_ack_when_a_persisted_commit_is_cancelled_before_return(self) -> None:
        """Given persisted COMMIT and held return; When cancelled; Then count no ack."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        entered, release = asyncio.Event(), asyncio.Event()
        async with self.scope() as session:
            original = session.repository.commit_batch

            async def held(commit: BatchCommit[DedupPolicy]) -> int:
                result = await original(commit)
                entered.set()
                await release.wait()
                return result

            batch = await self.sources.sources[0].fetch(None)
            repository = ObservedPollingRepository(session.repository, telemetry)
            with patch.object(session.repository, "commit_batch", held):
                operation = asyncio.create_task(repository.commit_batch(BatchCommit(
                    "feed", batch, self.parsed.snapshot.config_hash, ExternalIdDedup(),
                )))
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    operation.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await operation
                finally:
                    release.set()
                    await asyncio.gather(operation, return_exceptions=True)

            self.assertEqual(await repository.get_checkpoint("feed"), "next-page")
            self.assertEqual(telemetry.drain_records(), ())
            self.assertIn(OperationCount("commit_batch", 0, 0), telemetry.sample(2).operations)

    async def test_propagates_storage_exception_when_commit_fails(self) -> None:
        """Given failed storage; When committing; Then retain the exact error and record no ack."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        failure = StorageError("io")
        async with self.scope() as session:
            repository = ObservedPollingRepository(session.repository, telemetry)
            with (patch.object(session.repository, "commit_batch", side_effect=failure),
                  self.assertRaises(StorageError) as raised):
                await repository.commit_batch(BatchCommit(
                    "feed", SourceBatch(events=()), self.parsed.snapshot.config_hash,
                    ExternalIdDedup(),
                ))

        self.assertIs(raised.exception, failure)
        self.assertEqual(telemetry.drain_records(), ())

    async def test_records_success_when_source_runner_commits_duplicates(self) -> None:
        """Given a real SourceRunner; When empty and duplicate batches commit; Then mark success."""
        now = 10
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: now)
        async with self.scope() as session:
            repository = ObservedPollingRepository(session.repository, telemetry)
            runner = SourceRunner(
                self.sources.sources[0], repository,
                PollBinding("feed", self.parsed.snapshot.config_hash, ExternalIdDedup()),
                backlog_soft_limit=100, backlog_hard_limit=200,
                on_committed=lambda: None, reporter=telemetry,
            )

            await runner.run_once()
            now = 50
            await runner.run_once()
            empty = SourceBatch(events=())
            with patch.object(self.sources.sources[0], "fetch", return_value=empty):
                now = 75
                await runner.run_once()

            self.assertEqual(telemetry.sample(80).sources, (SourceStatus("feed", 75),))
            self.assertIn(OperationCount("commit_batch", 3, 1), telemetry.sample(80).operations)

    async def test_propagates_observer_bug_when_commit_was_acknowledged(self) -> None:
        """Given a broken observer; When commit returns; Then expose the bug without rollback."""
        failure = LookupError("observer defect")
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        async with self.scope() as session:
            repository = ObservedPollingRepository(session.repository, telemetry)
            batch = await self.sources.sources[0].fetch(None)

            with (patch.object(telemetry, "emit", side_effect=failure),
                  self.assertRaises(LookupError) as raised):
                await repository.commit_batch(BatchCommit(
                    "feed", batch, self.parsed.snapshot.config_hash, ExternalIdDedup(),
                ))

            self.assertEqual(await repository.get_checkpoint("feed"), "next-page")
            self.assertIs(raised.exception, failure)
