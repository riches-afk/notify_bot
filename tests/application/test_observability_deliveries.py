from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.application.observed_deliveries import ObservedDeliveryRepository
from relay_engine.contracts.repository import DeliveryRepository
from relay_engine.domain.errors import SendError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import CandidateQuery, ClaimQuery
from relay_engine.domain.runtime_status import OperationCount, RepositoryOutcome
from tests.infrastructure.delivery_fixture import DeliveryFixture


class ObservedDeliveryTests(DeliveryFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.telemetry = InMemoryTelemetry(("feed",), clock=lambda: self.now)
        self.inner = self.repository
        self.repository: DeliveryRepository = ObservedDeliveryRepository(self.inner, self.telemetry)

    async def test_counts_only_true_cas_when_success_is_acknowledged(self) -> None:
        """Given a live token; When success is repeated; Then count only the winning settlement."""
        claim = await self.claim()
        self.assertEqual(self.telemetry.drain_records(), ())

        self.assertTrue(await self.repository.finish_success(claim, SendResult(
            remote_message_id="private-remote-id", metadata={"private": "secret"},
        )))
        self.assertFalse(await self.repository.finish_success(claim, SendResult()))

        request = claim.request
        self.assertEqual(self.telemetry.drain_records(), (RepositoryOutcome(
            "finish_success", 1, event_id=request.event_id, route_id=request.route_id,
            target_id=request.target_id, delivery_id=request.delivery_id,
            attempt_no=claim.attempt_no,
        ),))
        self.assertIn(OperationCount("finish_success", 1, 1), self.telemetry.sample(1).operations)

    async def test_retains_lifetime_ordinal_when_release_refunds_the_cycle(self) -> None:
        """Given an unstarted claim; When reclaimed; Then report lifetime ordinal, not cycle."""
        first = await self.claim()
        self.assertTrue(await self.repository.release_unstarted(first))
        self.assertFalse(await self.repository.release_unstarted(first))
        second = await self.claim()
        self.assertEqual((second.attempt_no, second.cycle_attempt_no), (2, 1))

        error = SendError("unknown", code="send_timeout")
        self.assertTrue(await self.repository.finish_failure(second, error))
        self.assertFalse(await self.repository.finish_failure(second, error))

        records = self.telemetry.drain_records()
        outcomes = tuple(record for record in records if isinstance(record, RepositoryOutcome))
        self.assertEqual(len(outcomes), len(records))
        self.assertEqual(tuple(record.operation for record in outcomes),
                         ("release_unstarted", "finish_failure"))
        self.assertEqual(tuple(record.attempt_no for record in outcomes), (1, 2))
        self.assertEqual(tuple(record.error_code for record in outcomes),
                         ("send_not_started", "send_timeout"))
        self.assertEqual(self.scalar("SELECT outcome FROM delivery_attempts WHERE attempt_no=2"),
                         "unknown")

    async def test_records_no_attempt_when_preflight_rejection_wins(self) -> None:
        """Given a due candidate; When rejected twice; Then emit one rejection and no send."""
        candidate = await self.candidate()
        error = SendError("permanent", code="destination_invalid")

        self.assertTrue(await self.repository.reject_delivery(candidate, error))
        self.assertFalse(await self.repository.reject_delivery(candidate, error))

        request = candidate.request
        self.assertEqual(self.telemetry.drain_records(), (RepositoryOutcome(
            "reject_delivery", 1, event_id=request.event_id, route_id=request.route_id,
            target_id=request.target_id, delivery_id=request.delivery_id,
            error_code="destination_invalid",
        ),))
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM delivery_attempts"), 0)

    async def test_forwards_limits_and_filters_when_recovering_real_leases(self) -> None:
        """Given two expired claims; When excluding one; Then count recoveries, including zero."""
        candidates = await self.repository.list_due_candidates(CandidateQuery(self.now, 10))
        self.assertEqual(len(candidates), 2)
        self.assertEqual(
            await self.repository.read_snapshot_for_delivery(self.snapshot.config_hash),
            self.snapshot,
        )
        claims = await self.repository.claim_due(ClaimQuery(self.now, 1000, 2))
        self.now += 1001
        excluded = (claims[0].request.delivery_id,)
        self.assertEqual(self.telemetry.drain_records(), ())

        counts = [await self.repository.recover_expired_claims(
            self.now, limit=1, excluded_delivery_ids=excluded,
        ) for _ in range(2)]

        self.assertEqual(counts, [1, 0])
        self.assertIn(OperationCount("recover_expired_claims", 2, 1),
                      self.telemetry.sample(self.now).operations)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries WHERE status='sending'"), 1)

    async def test_emits_nothing_when_all_settlements_have_stale_tokens(self) -> None:
        """Given stale claim and candidate; When CAS fails; Then record no outcome."""
        candidate = await self.candidate()
        claim = await self.claim()
        stale = replace(claim, claim_token="stale")

        results = (await self.repository.finish_success(stale, SendResult()),
                   await self.repository.finish_failure(stale, SendError("unknown")),
                   await self.repository.release_unstarted(stale),
                   await self.repository.reject_delivery(candidate, SendError("permanent")))

        self.assertEqual(results, (False, False, False, False))
        self.assertEqual(self.telemetry.drain_records(), ())

    async def test_preserves_error_identity_when_settlement_or_recovery_raises(self) -> None:
        """Given failed storage; When settling or recovering; Then propagate without an ack."""
        claim = await self.claim()
        failure = StorageError("io")

        with (patch.object(self.inner, "finish_success", side_effect=failure),
              self.assertRaises(StorageError) as raised):
            await self.repository.finish_success(claim, SendResult())
        self.assertIs(raised.exception, failure)
        with (patch.object(self.inner, "recover_expired_claims", side_effect=failure),
              self.assertRaises(StorageError) as recovery):
            await self.repository.recover_expired_claims(self.now)

        self.assertIs(recovery.exception, failure)
        self.assertEqual(self.telemetry.drain_records(), ())
