import asyncio
from dataclasses import replace

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import DeliveryIntent, SendResult, SourceBatch, TextContent
from relay_engine.domain.repository import BatchCommit, ClaimQuery
from relay_engine.domain.runtime_status import OperationCount
from tests.application.streaming_fixture import StreamingFixture
from tests.application.ws_supervisor_fixture import batch


class RuntimeOutcomesTests(StreamingFixture):
    async def test_observes_shared_ports_when_all_pipeline_workers_run(self) -> None:
        """Given opt-in telemetry; When mixed pipeline runs; Then all workers use observed ports."""
        telemetry = InMemoryTelemetry(("feed", "live"), clock=lambda: 123)
        self.iterator.steps.extend((batch(), batch(), SourceBatch(events=())))
        async with open_streaming(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=telemetry,
            stream_reporter=telemetry, outcomes=telemetry, registry=self.registry,
            scheduler_factory=self.scheduler.factory,
        ) as session:
            self.assertEqual(telemetry.drain_records(), ())
            running = await self.start(session)
            try:
                await asyncio.wait_for(self.iterator.idle.wait(), 5)
                await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)

        metrics = dict(telemetry.metric_counts())
        self.assertEqual(metrics["source_fetch_success_total"], 3)
        self.assertEqual(metrics["inbound_inserted_total"], 1)
        self.assertEqual(metrics["inbound_duplicate_total"], 1)
        self.assertEqual(metrics["route_success_total"], 1)
        self.assertEqual(metrics["delivery_success_total"], 1)
        recovery = next(item for item in telemetry.sample(123).operations
                        if item.operation == "recover_expired_claims")
        self.assertGreaterEqual(recovery.calls, 1)
        self.assertEqual(recovery.affected, 0)
        self.assertEqual([item.last_success_at_ms for item in telemetry.sample(123).sources],
                         [None, 123])

    async def test_counts_only_winning_cas_when_exposed_delivery_port_settles_twice(self) -> None:
        """Given observed live storage; When a token settles twice; Then emit only one success."""
        telemetry = InMemoryTelemetry(("feed", "live"), clock=lambda: 123)
        async with open_streaming(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=telemetry,
            stream_reporter=telemetry, outcomes=telemetry, registry=self.registry,
            scheduler_factory=self.scheduler.factory,
        ) as session:
            commit: BatchCommit[DedupPolicy] = BatchCommit(
                "feed", batch(), self.parsed.snapshot.config_hash, ExternalIdDedup(),
            )
            await session.repository.commit_batch(commit)
            event, = await session.repository.list_due_events(2**62, 10)
            await session.repository.complete_routing(event.id, (DeliveryIntent(
                route_id="forward", target_id="destination", client_id="output",
                destination={"url_env": "OUTPUT_URL"}, content=TextContent(text="message"),
            ),))
            claim, = await session.deliveries.claim_due(ClaimQuery(2**62, 1000, 1))
            stale = replace(claim, claim_token="stale")

            self.assertFalse(await session.deliveries.finish_success(stale, SendResult()))
            self.assertTrue(await session.deliveries.finish_success(claim, SendResult()))
            self.assertFalse(await session.deliveries.finish_success(claim, SendResult()))

            self.assertIn(OperationCount("finish_success", 1, 1),
                          telemetry.sample(123).operations)
