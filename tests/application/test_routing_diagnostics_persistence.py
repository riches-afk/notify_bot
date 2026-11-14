import asyncio
from unittest.mock import patch

from relay_engine.application.diagnostics import BufferedDiagnostics
from relay_engine.application.processor_registry import processor_registry
from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.application.routing_worker import RoutingWorker
from relay_engine.domain.models import DeliveryIntent
from relay_engine.domain.routing_errors import RoutingFailure
from tests.application.routing_diagnostics_fixture import EvaluationClock, RoutingDiagnosticsFixture
from tests.application.test_routing_session import titled
from tests.infrastructure.routing_gate import RoutingGateFixture


class RoutingDiagnosticPersistenceTests(RoutingDiagnosticsFixture):
    async def test_counts_requested_intents_when_completion_is_a_normal_noop(self) -> None:
        # Given a due-event observation retained after another caller already completed it.
        await self.ingest_historic((titled("one"),))
        events = await self.repository.list_due_events(self.now, 50)
        await self.repository.complete_routing(events[0].id, ())

        # When the real complete_routing port returns None for already completed work.
        with patch.object(self.repository, "list_due_events", return_value=events):
            await self.worker.run_once()

        # Then the call ACK reports one requested intent, never an invented new-delivery count.
        records = self.diagnostics.drain_records()
        ack = records[-1]
        self.assertEqual((ack.detail.stage, ack.detail.outcome, ack.detail.reason),
                         ("fanout", "succeeded", "storage"))
        self.assertEqual(ack.detail.measurements.item_count, 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 0)

    async def test_emits_no_ack_when_failure_persistence_is_cancelled(self) -> None:
        # Given a failed evaluation blocked at the failure-persistence boundary.
        await self.ingest_historic((titled("poison", "unused"),))
        entered = asyncio.Event()
        hold = asyncio.Event()

        async def cancelled_failure(event_id: str, failure: RoutingFailure) -> None:
            entered.set()
            await hold.wait()

        async def rejected_completion(
            event_id: str, intents: tuple[DeliveryIntent, ...],
        ) -> None:
            raise AssertionError("poison evaluation must not complete")

        self.sql("DROP TRIGGER routing_snapshots_immutable; "
                 "UPDATE routing_snapshots SET rules_json='{';")

        # When cancellation interrupts the awaited failure write rather than a normal return.
        with (patch.object(self.repository, "fail_routing", cancelled_failure),
              patch.object(self.repository, "complete_routing", rejected_completion)):
            task = asyncio.create_task(self.worker.run_once())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                hold.set()
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        # Then the durable attempt remains unchanged and diagnostics contain no write ACK.
        records = self.diagnostics.drain_records()
        self.assertFalse(any(record.detail.reason == "storage" for record in records))
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 0)


class RoutingDiagnosticCommitCancellationTests(RoutingGateFixture):
    async def test_emits_no_ack_when_cancelled_commit_later_becomes_durable(self) -> None:
        # Given real SQLite completion paused after COMMIT has been queued.
        diagnostics = BufferedDiagnostics("routing_run", clock=lambda: 1234)
        worker = RoutingWorker(
            self.repository, RoutingCompiler(processor_registry(discover=False)),
            clock=lambda: self.now, diagnostics=diagnostics, monotonic=EvaluationClock(),
        )
        self.sql("UPDATE incoming_events SET payload_json=json_set(payload_json, '$.content', "
                 "json('{\"kind\":\"json\",\"value\":{\"title\":\"ready\"}}'));")
        await self.gate_commit()
        queued = asyncio.Event()
        original = self.connection.rollback

        async def rollback() -> None:
            queued.set()
            await original()

        # When cancellation follows queued COMMIT, physically drain before returning cancellation.
        with patch.object(self.connection, "rollback", rollback):
            task = asyncio.create_task(worker.run_once())
            try:
                await asyncio.wait_for(self.entered.wait(), 5)
                task.cancel()
                await asyncio.wait_for(queued.wait(), 5)
                self.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
            finally:
                self.release.set()
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        # Then durable recovery is possible, but no normal-return ACK was claimed.
        records = diagnostics.drain_records()
        self.assertFalse(any(record.detail.reason == "storage" for record in records))
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "routed")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)
