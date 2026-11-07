from dataclasses import replace

from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.models import SendResult
from tests.infrastructure.delivery_fixture import DeliveryFixture


class DeliveryPreflightTests(DeliveryFixture):
    async def test_rejects_without_attempt_when_preflight_failure_is_permanent(self) -> None:
        """Given pending work and missing configuration; When rejecting; Then die without a send."""
        candidate = await self.candidate()

        changed = await self.repository.reject_delivery(
            candidate, SendError("permanent", code="secret_missing"),
        )

        self.assertTrue(changed)
        self.assertEqual(self.rows("SELECT status, attempts, completed_at_ms FROM deliveries "
                                   "WHERE target_id='first'"), (("dead", 0, self.now),))
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 0)
        self.assertEqual(self.rows("SELECT origin_kind, origin_id, reason_code, state "
                                   "FROM dead_letters"),
                         (("delivery", candidate.request.delivery_id, "secret_missing", "open"),))
        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("routed", 0),))

    async def test_changes_nothing_when_preflight_candidate_is_already_sending(self) -> None:
        """Given a stale candidate; When rejecting after claim; Then retain current ownership."""
        candidate = await self.candidate()
        await self.claim()
        before = self.state()

        changed = await self.repository.reject_delivery(candidate, SendError("permanent"))

        self.assertFalse(changed)
        self.assertEqual(self.state(), before)

    async def test_changes_nothing_when_preflight_rejection_is_repeated(self) -> None:
        """Given a rejected delivery; When rejection repeats; Then keep exactly one DLQ record."""
        candidate = await self.candidate()
        await self.repository.reject_delivery(candidate, SendError("permanent"))
        before = self.state()

        changed = await self.repository.reject_delivery(candidate, SendError("permanent"))

        self.assertFalse(changed)
        self.assertEqual(self.state(), before)

    async def test_refuses_remapping_when_candidate_binding_does_not_match_storage(self) -> None:
        """Given changed candidate bindings; When rejecting; Then never remap historical work."""
        candidate = await self.candidate()
        candidates = (
            replace(candidate, client_id="different"),
            replace(candidate, config_hash="f" * 64),
            replace(candidate, request=candidate.request.model_copy(update={"target_id": "other"})),
        )
        before = self.state()

        for changed in candidates:
            with self.subTest(candidate=changed.client_id):
                self.assertFalse(await self.repository.reject_delivery(
                    changed, SendError("permanent", code="client_incompatible"),
                ))

        self.assertEqual(self.state(), before)

    async def test_rejects_nonpermanent_errors_when_preflight_is_called(self) -> None:
        """Given a retryable preflight error; When rejecting; Then leave the work untouched."""
        candidate = await self.candidate()
        before = self.state()

        with self.assertRaises(ValueConstraintError):
            await self.repository.reject_delivery(candidate, SendError("transient"))

        self.assertEqual(self.state(), before)

    async def test_refunds_once_when_claim_is_released_before_send(self) -> None:
        """Given known unstarted work; When releasing twice; Then refund once and retain history."""
        claim = replace(await self.claim(), cycle_attempt_no=100, attempt_no=999)
        self.now += 1

        self.assertTrue(await self.repository.release_unstarted(claim))
        self.assertFalse(await self.repository.release_unstarted(claim))

        self.assertEqual(self.rows("SELECT status, attempts, next_attempt_at_ms, claim_token, "
            "lease_until_ms, completed_at_ms FROM deliveries WHERE target_id='first'"),
            (("pending", 0, self.now, None, None, None),))
        self.assertEqual(self.rows("SELECT attempt_no, outcome, error_code, error_summary "
            "FROM delivery_attempts"),
            ((1, "unknown", "send_not_started", "delivery was released before sending started"),))
        next_claim = await self.claim()
        self.assertEqual((next_claim.attempt_no, next_claim.cycle_attempt_no), (2, 1))
        self.assertNotEqual(next_claim.claim_token, claim.claim_token)

    async def test_does_not_refund_when_send_has_already_completed(self) -> None:
        """Given a completed send; When releasing; Then preserve both accounting and outcome."""
        claim = await self.claim()
        await self.repository.finish_success(claim, SendResult())
        before = self.state()

        changed = await self.repository.release_unstarted(claim)

        self.assertFalse(changed)
        self.assertEqual(self.state(), before)
