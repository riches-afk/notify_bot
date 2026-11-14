import asyncio
from unittest.mock import patch

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.application.observed_deliveries import ObservedDeliveryRepository
from relay_engine.contracts.client import Client
from relay_engine.domain.errors import SendError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import DeliveryCandidate, DeliveryClaim
from relay_engine.domain.runtime_status import RepositoryOutcome
from tests.application.delivery_diagnostic_fixture import DeliveryDiagnosticFixture


class DeliveryDiagnosticAckTests(DeliveryDiagnosticFixture):
    async def test_marks_failure_not_applied_when_external_recovery_wins(self) -> None:
        """Given a held failing send; When its lease is recovered; Then failure ACK is skipped."""
        await self.seed()
        self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now + 1_000_000} "
                 "WHERE target_id='second'")
        repository, runtime = await self.resources()
        for client in self.factory.clients:
            client.gate = asyncio.Event()
            client.send_error = SendError("transient")
        dispatcher = self.traced(repository, runtime)
        running = asyncio.create_task(dispatcher.run_once(1))
        try:
            request = await asyncio.wait_for(self.factory.clients[0].requests.get(), 5)
            self.now += 120_000
            await repository.recover_expired_claims(self.now)
        finally:
            for client in self.factory.clients:
                assert client.gate is not None
                client.gate.set()
            await asyncio.wait_for(running, 5)

        ack = self.records("settle")[-1]
        self.assertEqual((ack.detail.outcome, ack.detail.measurements.changed), ("skipped", False))
        self.assertEqual(ack.correlation.delivery_id, request.delivery_id)

    async def test_marks_rejection_not_applied_when_candidate_is_no_longer_due(self) -> None:
        """Given permanent preflight failure; When candidate eligibility changes; Then skip ACK."""
        await self.seed()
        repository, runtime = await self.resources()
        for client in self.factory.clients:
            client.validation_error = SendError("permanent")
        dispatcher = self.traced(repository, runtime)
        original = repository.reject_delivery

        async def raced(candidate: DeliveryCandidate, error: SendError) -> bool:
            self.sql(f"UPDATE deliveries SET next_attempt_at_ms={self.now + 1000}")
            return await original(candidate, error)

        with patch.object(repository, "reject_delivery", raced):
            await dispatcher.run_once(1)

        ack = self.records("settle")[-1].detail
        self.assertEqual((ack.outcome, ack.measurements.changed), ("skipped", False))
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters"), 0)

    async def test_marks_release_not_applied_when_unstarted_token_is_stale(self) -> None:
        """Given an unstarted job; When recovery wins before release; Then report the false ACK."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.traced(repository, runtime)
        original_start, original_release = dispatcher._jobs.start, repository.release_unstarted

        def stop(claim: DeliveryClaim, client: Client) -> None:
            original_start(claim, client)
            dispatcher.stop()

        async def raced(claim: DeliveryClaim) -> bool:
            self.now += 120_000
            await repository.recover_expired_claims(self.now)
            return await original_release(claim)

        with (patch.object(dispatcher._jobs, "start", stop),
              patch.object(repository, "release_unstarted", raced)):
            await dispatcher.run_once(1)

        ack = self.records("release")[-1].detail
        self.assertEqual((ack.outcome, ack.measurements.changed), ("skipped", False))

    async def test_emits_no_ack_when_cancellation_follows_storage_commit(self) -> None:
        """Given committed settlement; When its return is cancelled; Then no ACK is logged."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.traced(repository, runtime)
        original = repository.finish_success
        committed, gate = asyncio.Event(), asyncio.Event()

        async def held(claim: DeliveryClaim, result: SendResult) -> bool:
            acknowledged = await original(claim, result)
            committed.set()
            await gate.wait()
            return acknowledged

        with patch.object(repository, "finish_success", held):
            running = asyncio.create_task(dispatcher.run_once(1))
            try:
                await asyncio.wait_for(committed.wait(), 5)
                running.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
            finally:
                gate.set()
                await asyncio.gather(running, return_exceptions=True)

        self.assertEqual([record.detail.outcome for record in self.records("settle")], ["started"])
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='succeeded'"), 1)

    async def test_preserves_info_observations_when_diagnostics_share_the_repository(self) -> None:
        """Given observed SQLite; When DEBUG traces one send; Then INFO counts its ACK once."""
        await self.seed()
        repository, runtime = await self.resources()
        telemetry = InMemoryTelemetry((), clock=lambda: self.now)
        dispatcher = self.traced(ObservedDeliveryRepository(repository, telemetry), runtime)

        await dispatcher.run_once(1)

        self.assertEqual([(record.operation, record.affected)
                          for record in telemetry.drain_records()
                          if isinstance(record, RepositoryOutcome)],
                         [("recover_expired_claims", 0), ("finish_success", 1)])
