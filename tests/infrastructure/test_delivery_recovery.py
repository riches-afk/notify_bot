from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.models import SendResult
from relay_engine.domain.repository import CandidateQuery, ClaimQuery
from tests.infrastructure.delivery_fixture import DeliveryFixture, intent


class DeliveryRecoveryTests(DeliveryFixture):
    async def test_marks_unknown_and_retries_when_expired_claim_has_budget(self) -> None:
        """Given a crashed claim; When its lease expires; Then retry without charging attempts."""
        claim = await self.claim()
        self.now += 120_000

        changed = await self.repository.recover_expired_claims(self.now)

        self.assertEqual(changed, 1)
        self.assertEqual(self.rows("SELECT status, attempts, next_attempt_at_ms, claim_token, "
            "lease_until_ms FROM deliveries WHERE target_id='first'"),
            (("retry", 1, self.now + 2000, None, None),))
        self.assertEqual(self.rows("SELECT outcome, error_code, finished_at_ms "
            "FROM delivery_attempts"), (("unknown", "lease_expired", self.now),))
        self.assertEqual(await self.repository.recover_expired_claims(self.now), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), claim.attempt_no)

    async def test_rejects_all_old_results_when_recovery_and_takeover_change_token(self) -> None:
        """Given a reclaimed delivery; When old handlers arrive; Then change nothing."""
        old = await self.claim()
        self.now += 120_000
        await self.repository.recover_expired_claims(self.now)
        self.now += 2000
        current = await self.claim()
        before = self.state()

        self.assertFalse(await self.repository.finish_success(old, SendResult()))
        self.assertFalse(await self.repository.finish_failure(old, SendError("permanent")))
        self.assertFalse(await self.repository.release_unstarted(old))

        self.assertNotEqual(old.claim_token, current.claim_token)
        self.assertEqual((current.attempt_no, current.cycle_attempt_no), (2, 2))
        self.assertEqual(self.state(), before)

    async def test_dies_without_seventh_claim_when_sixth_started_attempt_expires(self) -> None:
        """Given a sixth expired attempt; When recovering; Then atomically die with one DLQ."""
        for _ in range(5):
            claim = await self.claim()
            await self.repository.finish_failure(claim, SendError("transient"))
            self.now += 100_000
        sixth = await self.claim()
        self.now += 120_000

        changed = await self.repository.recover_expired_claims(self.now)

        self.assertEqual(changed, 1)
        self.assertEqual(self.rows(
            "SELECT status, attempts FROM deliveries WHERE target_id='first'"), (("dead", 6),))
        self.assertEqual(self.rows("SELECT outcome, error_code FROM delivery_attempts "
                                   "WHERE attempt_no=6"), (("unknown", "lease_expired"),))
        self.assertEqual(self.rows("SELECT origin_id, reason_code, state FROM dead_letters"),
                         ((sixth.request.delivery_id, "lease_expired", "open"),))
        self.assertEqual(await self.repository.recover_expired_claims(self.now), 0)
        self.assertEqual(await self.repository.claim_due(ClaimQuery(
            self.now, 100, 10, (sixth.request.delivery_id,),
        )), ())
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 6)

    async def test_dies_without_history_when_pending_budget_is_exhausted(self) -> None:
        """Given exhausted pending work; When claiming; Then do not create a seventh attempt."""
        candidate = await self.candidate()
        self.sql("UPDATE deliveries SET attempts=6 WHERE target_id='first'")

        claims = await self.repository.claim_due(ClaimQuery(
            self.now, 100, 1, (candidate.request.delivery_id,),
        ))

        self.assertEqual(claims, ())
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM dead_letters WHERE state='open'"), 1)
        self.assertEqual(self.scalar("SELECT status FROM deliveries WHERE target_id='first'"),
                         "dead")

    async def test_filters_before_limit_when_many_expired_claims_are_guarded(self) -> None:
        """Given many guarded expired claims; When recovering one; Then find unguarded work."""
        await self.seed(tuple(intent(f"busy-{index}") for index in range(60)), "many-expired")
        claims = await self.repository.claim_due(ClaimQuery(self.now, 100, 1000))
        active = tuple(claim.request.delivery_id for claim in claims
                       if claim.request.target_id != "second")
        self.now += 100

        changed = await self.repository.recover_expired_claims(
            self.now, limit=1, excluded_delivery_ids=active,
        )

        self.assertEqual(changed, 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM deliveries WHERE status='sending'"), 61)
        self.assertEqual(self.scalar("SELECT status FROM deliveries WHERE target_id='second'"),
                         "retry")

    async def test_keeps_active_claim_when_lease_has_not_expired(self) -> None:
        """Given a live lease; When recovery runs; Then leave its started history untouched."""
        await self.claim()
        before = self.state()

        changed = await self.repository.recover_expired_claims(self.now + 119_999)

        self.assertEqual(changed, 0)
        self.assertEqual(self.state(), before)

    async def test_validates_recovery_query_when_public_arguments_are_invalid(self) -> None:
        """Given invalid scan inputs; When recovering; Then reject them before accessing SQL."""
        for now, limit, excluded in ((-1, 1, ()), (0, 0, ()), (0, 1001, ()),
                                     (0, 1, ("",)), (0, 1, ("same", "same"))):
            with (
                self.subTest(now=now, limit=limit, excluded=excluded),
                self.assertRaises(ValueConstraintError),
            ):
                await self.repository.recover_expired_claims(
                    now, limit=limit, excluded_delivery_ids=excluded,
                )

    async def test_preserves_lifetime_ordinal_when_admin_resets_only_cycle_count(self) -> None:
        """Given six attempts and an admin reset; When claiming; Then start ordinal seven."""
        for _ in range(6):
            claim = await self.claim()
            await self.repository.finish_failure(claim, SendError("transient"))
            self.now += 100_000
        self.sql(f"""UPDATE dead_letters SET state='requeued', requeue_count=1,
            requeued_at_ms={self.now}; UPDATE deliveries SET status='pending', attempts=0,
            completed_at_ms=NULL, next_attempt_at_ms={self.now} WHERE target_id='first';""")

        seventh = await self.claim()

        self.assertEqual(seventh.request.delivery_id, claim.request.delivery_id)
        self.assertEqual((seventh.attempt_no, seventh.cycle_attempt_no), (7, 1))
        self.assertEqual(self.scalar("SELECT count(*) FROM delivery_attempts"), 7)
        await self.repository.finish_failure(seventh, SendError("permanent"))
        self.assertFalse(await self.repository.finish_failure(seventh, SendError("permanent")))
        self.assertEqual(self.rows("SELECT state, count(*) FROM dead_letters GROUP BY state "
                                   "ORDER BY state"), (("open", 1), ("requeued", 1)))
        candidates = await self.repository.list_due_candidates(CandidateQuery(self.now, 1000))
        self.assertEqual(tuple(item.request.target_id for item in candidates), ("second",))
