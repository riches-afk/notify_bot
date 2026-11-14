import asyncio
from unittest.mock import patch

from relay_engine.contracts.client import Client
from relay_engine.domain.errors import SendError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import CandidateQuery, ClaimQuery, DeliveryClaim
from tests.application.delivery_diagnostic_fixture import DeliveryDiagnosticFixture


class DeliveryDiagnosticsTests(DeliveryDiagnosticFixture):
    async def test_records_phases_when_sqlite_success_is_acknowledged(self) -> None:
        """Given real SQLite and a fake Client; When sent; Then trace entry before durable ACK."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.traced(repository, runtime)

        count = await dispatcher.run_once(1)

        self.assertEqual(count, 1)
        records = self.diagnostics.drain_records()
        correlated = [record for record in records if record.correlation.delivery_id is not None]
        self.assertEqual([(record.detail.stage, record.detail.outcome) for record in correlated], [
            ("admission", "succeeded"), ("claim", "started"), ("claim", "succeeded"),
            ("send", "started"), ("send", "succeeded"), ("settle", "started"),
            ("settle", "succeeded"), ("admission", "succeeded"),
        ])
        self.assertTrue(correlated[-2].detail.measurements.changed)
        self.assertEqual(correlated[3].correlation.attempt_no, 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='succeeded'"), 1)

    async def test_records_only_failure_ack_when_send_error_is_handled(self) -> None:
        """Given a transient failure; When settled; Then report ACK without retry/DLQ claims."""
        await self.seed()
        repository, runtime = await self.resources()
        for client in self.factory.clients:
            client.send_error = SendError("transient")
        dispatcher = self.traced(repository, runtime)

        await dispatcher.run_once(1)

        records = self.diagnostics.drain_records()
        send = [record.detail for record in records if record.detail.stage == "send"]
        settle = [record.detail for record in records if record.detail.stage == "settle"]
        self.assertEqual([(detail.outcome, detail.reason) for detail in send],
                         [("started", "request"), ("failed", "destination")])
        self.assertEqual([(detail.outcome, detail.reason, detail.measurements.changed)
                          for detail in settle],
                         [("started", "destination", None), ("succeeded", "destination", True)])
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='retry'"), 1)

    async def test_marks_not_applied_when_success_token_is_stale(self) -> None:
        """Given a send tail; When external recovery invalidates its token; Then ACK is skipped."""
        repository, runtime, client = await self.physical()
        dispatcher = self.traced(repository, runtime)
        running = asyncio.create_task(dispatcher.run_once(1))
        try:
            await asyncio.wait_for(client.physical_entered.wait(), 5)
            self.now += 120_000
            await repository.recover_expired_claims(self.now)
        finally:
            client.release.set()
            await asyncio.wait_for(running, 5)

        ack = self.records("settle")[-1].detail
        self.assertEqual((ack.outcome, ack.measurements.changed), ("skipped", False))
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='succeeded'"), 0)

    async def test_records_applied_rejection_when_preflight_is_permanent(self) -> None:
        """Given invalid destination preflight; When rejected; Then ACK is not a new DLQ claim."""
        await self.seed()
        repository, runtime = await self.resources()
        for client in self.factory.clients:
            client.validation_error = SendError("permanent", code="destination_invalid")
        dispatcher = self.traced(repository, runtime)

        await dispatcher.run_once(1)

        records = self.diagnostics.drain_records()
        self.assertFalse(any(record.detail.stage in ("send", "claim") for record in records))
        ack = [record for record in records if record.detail.stage == "settle"][-1]
        self.assertEqual((ack.detail.outcome, ack.detail.reason, ack.detail.measurements.changed),
                         ("succeeded", "destination", True))
        self.assertIsNone(ack.correlation.attempt_no)
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 0)

    async def test_records_empty_claim_when_an_exact_claim_loses(self) -> None:
        """Given a raced candidate; When claim returns empty; Then trace no claim or send."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.traced(repository, runtime)

        async def unavailable(query: ClaimQuery) -> tuple[DeliveryClaim, ...]:
            return ()

        with patch.object(repository, "claim_due", unavailable):
            count = await dispatcher.run_once(1)

        self.assertEqual(count, 0)
        claim = self.records("claim")[-1].detail
        self.assertEqual((claim.outcome, claim.reason, claim.measurements.item_count),
                         ("skipped", "empty", 0))

    async def test_records_release_ack_when_stop_wins_before_send_entry(self) -> None:
        """Given a queued job; When stop wins entry; Then refund once and emit its normal ACK."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.traced(repository, runtime)
        original = dispatcher._jobs.start

        def stop(claim: DeliveryClaim, client: Client) -> None:
            original(claim, client)
            dispatcher.stop()

        with patch.object(dispatcher._jobs, "start", stop):
            await dispatcher.run_once(1)

        records = self.diagnostics.drain_records()
        self.assertFalse(any(record.detail.stage == "send" for record in records))
        release = [record.detail for record in records if record.detail.stage == "release"]
        self.assertEqual([(detail.outcome, detail.measurements.changed) for detail in release],
                         [("started", None), ("succeeded", True)])
        self.assertEqual(self.scalar("SELECT sum(attempts) FROM deliveries"), 0)

    async def test_records_actual_count_when_expired_claim_is_recovered(self) -> None:
        """Given one expired SQLite claim; When scanning; Then use the returned recovery count."""
        await self.seed()
        repository, runtime = await self.resources()
        candidate = (await repository.list_due_candidates(CandidateQuery(self.now, 1)))[0]
        await repository.claim_due(ClaimQuery(self.now, 120_000, 1,
                                             (candidate.request.delivery_id,)))
        self.now += 120_000
        dispatcher = self.traced(repository, runtime)

        await dispatcher.run_once(1)

        recovery = self.records("recover")
        self.assertEqual(recovery[0].detail.measurements.item_count, 1)
        self.assertEqual(recovery[0].detail.reason, "lease")

    async def test_records_no_ack_when_settlement_raises_the_owned_fatal(self) -> None:
        """Given a repository defect; When success settlement raises; Then retain its identity."""
        await self.seed()
        repository, runtime = await self.resources()
        dispatcher = self.traced(repository, runtime)
        failure = RuntimeError("private storage defect")

        async def fail(claim: DeliveryClaim, result: SendResult) -> bool:
            raise failure

        with (patch.object(repository, "finish_success", fail),
              self.assertRaises(RuntimeError) as got):
            await dispatcher.run_once(1)

        self.assertIs(got.exception, failure)
        self.assertEqual([record.detail.outcome for record in self.records("settle")], ["started"])
