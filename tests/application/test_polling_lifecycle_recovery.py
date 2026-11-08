import sqlite3
from contextlib import closing
from unittest.mock import patch

from relay_engine.application.polling import open_polling
from relay_engine.application.routing import open_routing
from relay_engine.domain.inbox import ExternalIdDedup
from relay_engine.domain.models import SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit, CandidateQuery, ClaimQuery
from relay_engine.infrastructure.sqlite_delivery import open_delivery_inbox
from tests.application.polling_fixture import GatedScheduler, PollingFixture


class PollingRecoveryTests(PollingFixture):
    async def test_recovers_expired_claims_when_run_precedes_scheduler_start(self) -> None:
        """Given an abandoned claim; When starting; Then recover it before poll intervals start."""
        async with open_routing(
            self.settings, registry=self.registry, clock=lambda: 1000,
        ) as routing:
            await routing.repository.persist_snapshot(self.parsed.snapshot)
            await routing.repository.commit_batch(BatchCommit(
                "feed", SourceBatch(events=(SourceEvent(
                    external_id="abandoned", content=TextContent(text="recover"),
                ),)), self.parsed.snapshot.config_hash, ExternalIdDedup(),
            ))
            await routing.worker.run_once()
        async with open_delivery_inbox(self.settings, clock=lambda: 1000) as deliveries:
            candidate = (await deliveries.list_due_candidates(CandidateQuery(1000, 1)))[0]
            await deliveries.claim_due(ClaimQuery(
                1000, 120_000, 1, (candidate.request.delivery_id,),
            ))
        observed: list[tuple[str, str]] = []
        original = GatedScheduler.start

        def start(scheduler: GatedScheduler) -> None:
            with closing(sqlite3.connect(self.path)) as connection:
                row = connection.execute(
                    "SELECT deliveries.status, delivery_attempts.outcome FROM deliveries "
                    "JOIN delivery_attempts ON deliveries.id=delivery_attempts.delivery_id",
                ).fetchone()
                assert row is not None
                observed.append((row[0], row[1]))
            original(scheduler)

        with patch.object(GatedScheduler, "start", start):
            async with open_polling(
                self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
                registry=self.registry, scheduler_factory=self.scheduler.factory,
                clock=lambda: 122_000, jitter=lambda: 1.0,
            ) as session:
                running = await self.start(session)
                session.stop()
                await running

        self.assertEqual(observed, [("retry", "unknown")])
        self.assertEqual(self.sources.sources[0].checkpoints, [])
