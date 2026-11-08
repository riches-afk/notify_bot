import asyncio
import sqlite3
from contextlib import closing
from unittest.mock import patch

from relay_engine.application.routing import open_routing
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.inbox import ExternalIdDedup
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.repository import BatchCommit, CandidateQuery, ClaimQuery
from relay_engine.infrastructure.polling_scheduler import ApsPollingScheduler
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from tests.application.polling_fixture import GatedScheduler
from tests.application.streaming_fixture import StreamingFixture
from tests.application.ws_supervisor_fixture import batch


class StreamingRecoveryTests(StreamingFixture):
    async def test_recovers_expired_claim_when_stream_jobs_have_not_started(self) -> None:
        """Given an abandoned claim; When run starts; Then recover before scheduler and streams."""
        async with open_routing(
            self.settings, registry=self.registry, clock=lambda: 1000,
        ) as routing:
            await routing.repository.persist_snapshot(self.parsed.snapshot)
            await routing.repository.commit_batch(BatchCommit(
                "live", batch("abandoned"), self.parsed.snapshot.config_hash, ExternalIdDedup(),
            ))
            await routing.worker.run_once()
        async with open_delivery_inbox(self.settings, clock=lambda: 1000) as deliveries:
            candidate = (await deliveries.list_due_candidates(CandidateQuery(1000, 1)))[0]
            await deliveries.claim_due(ClaimQuery(
                1000, 120_000, 1, (candidate.request.delivery_id,),
            ))
        observed: list[tuple[str, str]] = []
        original = self.scheduler.start

        def start(scheduler: GatedScheduler) -> None:
            self.assertEqual(self.stream.checkpoints, [])
            with closing(sqlite3.connect(self.path)) as connection:
                row = connection.execute(
                    "SELECT deliveries.status, delivery_attempts.outcome FROM deliveries "
                    "JOIN delivery_attempts ON deliveries.id=delivery_attempts.delivery_id",
                ).fetchone()
                assert row is not None
                observed.append((row[0], row[1]))
            original()

        with patch.object(GatedScheduler, "start", start):
            async with open_streaming(
                self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
                stream_reporter=self.stream_reports, registry=self.registry,
                scheduler_factory=self.scheduler.factory, clock=lambda: 122_000, jitter=lambda: 1.0,
            ) as session:
                running = await self.start(session)
                await asyncio.wait_for(self.iterator.idle.wait(), 5)
                session.stop()
                await asyncio.wait_for(running, 5)

        self.assertEqual(observed, [("retry", "unknown")])

    async def test_runs_native_zero_job_scheduler_when_only_streaming_is_enabled(self) -> None:
        """Given WS-only configuration; When running; Then use the existing native scheduler."""
        self.configure((self.parsed.config.sources[1],))
        before = asyncio.all_tasks()

        async with open_streaming(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
            stream_reporter=self.stream_reports, registry=self.registry,
        ) as session:
            running = asyncio.create_task(session.run())
            try:
                await asyncio.wait_for(self.iterator.idle.wait(), 5)
                self.assertIsInstance(session._lifecycle.scheduler, ApsPollingScheduler)
                scheduler = session._lifecycle.scheduler
                assert isinstance(scheduler, ApsPollingScheduler)
                self.assertEqual(scheduler._source_ids, set())
                self.assertTrue(scheduler._started)
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)

        self.assertEqual(asyncio.all_tasks(), before)

    async def test_delivers_stream_when_http_fetch_is_still_blocked(self) -> None:
        """Given a held HTTP fetch; When a stream batch arrives; Then it routes independently."""
        self.iterator.steps.append(batch("independent"))

        async with self.scope() as session:
            source = self.sources.sources[0]
            source.release.clear()
            running = await self.start(session)
            polling = asyncio.create_task(self.scheduler.jobs[0].operation())
            try:
                await asyncio.wait_for(source.entered.wait(), 5)
                request = await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)
                self.assertEqual(request.content, batch().events[0].content)
                self.assertFalse(polling.done())
            finally:
                session.stop()
                source.release.set()
                await asyncio.wait_for(polling, 5)
                await asyncio.wait_for(running, 5)

    async def test_keeps_durable_seed_when_nonreplay_stream_is_idle(self) -> None:
        """Given generic durable progress; When stopping idle stream; Then retain it unchanged."""
        async with self.scope() as session:
            await session.repository.commit_batch(BatchCommit(
                "live", SourceBatch(events=(), has_checkpoint=True, checkpoint="retained"),
                self.parsed.snapshot.config_hash, ExternalIdDedup(),
            ))
            running = await self.start(session)
            await asyncio.wait_for(self.iterator.idle.wait(), 5)

            session.stop()
            session.stop()
            await asyncio.wait_for(running, 5)

            self.assertEqual(await session.repository.get_checkpoint("live"), "retained")
            self.assertEqual(self.iterator.cancellations, 1)
