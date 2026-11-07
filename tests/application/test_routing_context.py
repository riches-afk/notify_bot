import asyncio

from relay_engine.application.routing import open_routing
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.processor_fixture import BlockingProcessor, FixedFactory, blocking_snapshot
from tests.application.routing_sqlite_fixture import RoutingSqliteFixture
from tests.application.test_routing_session import titled


class RoutingContextTests(RoutingSqliteFixture):
    async def test_leaves_work_pending_when_session_is_opened_without_explicit_run(self) -> None:
        # Given persisted due work and no background task requested by the caller.
        await self.ingest_historic((titled("one"),))

        # When another public session is composed on the same durable inbox.
        async with open_routing(
            SqliteSettings(self.path), registry=self.registry, clock=lambda: self.now,
        ):
            # Then composition itself has neither routed work nor constructed clients.
            self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "pending")
            self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 0)

    async def test_drains_explicit_run_when_context_exits_during_processing(self) -> None:
        # Given an explicitly started run paused in an event, with later work still pending.
        processor = BlockingProcessor()
        self.registry.register("processors", "block", FixedFactory(processor))
        snapshot = blocking_snapshot()
        await self.ingest((titled("first"),), snapshot)
        self.now += 1
        await self.ingest((titled("later"),), snapshot)
        async with asyncio.TaskGroup() as tasks:
            async with open_routing(
                SqliteSettings(self.path), registry=self.registry, clock=lambda: self.now,
            ) as session:
                run = tasks.create_task(session.worker.run())
                await processor.entered.wait()

                # When leaving the context while the current event is allowed to finish.
                asyncio.get_running_loop().call_soon(processor.release.set)

            # Then the run has drained before storage closes, without starting later work.
            self.assertTrue(run.done())
            self.assertEqual(processor.calls, 1)
            self.assertEqual(self.scalar(
                "SELECT status FROM incoming_events WHERE external_id='first'"
            ), "routed")
            self.assertEqual(self.scalar(
                "SELECT status FROM incoming_events WHERE external_id='later'"
            ), "pending")

    async def test_recovers_after_reopen_when_prior_session_already_completed_fanout(self) -> None:
        # Given a separate session that routes existing work and closes its database handle.
        async with open_routing(
            SqliteSettings(self.path), registry=self.registry, clock=lambda: self.now,
        ) as first:
            snapshot = blocking_snapshot()
            processor = BlockingProcessor()
            processor.release.set()
            self.registry.register("processors", "block", FixedFactory(processor))
            await first.repository.persist_snapshot(snapshot)
            commit: BatchCommit[DedupPolicy] = BatchCommit(
                "feed", SourceBatch(events=(titled("one"),)),
                snapshot.config_hash, ExternalIdDedup(),
            )
            await first.repository.commit_batch(commit)
            await first.worker.run_once()

        # When reopening through the same public API after completion.
        async with open_routing(
            SqliteSettings(self.path), registry=self.registry, clock=lambda: self.now,
        ) as reopened:
            examined = await reopened.worker.run_once()

        # Then durable completion prevents duplicate fan-out after reopening.
        self.assertEqual(examined, 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)
