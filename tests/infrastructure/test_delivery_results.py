from dataclasses import replace

from relay_engine.domain.delivery_errors import delivery_error_summary
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.errors import SendError, SendErrorCategory, ValueConstraintError
from relay_engine.domain.models import SendResult
from tests.infrastructure.delivery_fixture import DeliveryFixture, intent


class DeliveryResultTests(DeliveryFixture):
    async def test_keeps_siblings_independent_when_one_succeeds_and_one_retries(self) -> None:
        """Given two claimed targets; When recording distinct results; Then only B retries."""
        first = await self.claim()
        second = await self.claim("second")

        self.assertTrue(await self.repository.finish_success(first, SendResult(
            remote_message_id="remote-1", metadata={"private": "https://secret/payload"},
        )))
        self.assertTrue(await self.repository.finish_failure(second, SendError("transient")))

        self.assertEqual(self.rows("""SELECT target_id, status, attempts, remote_message_id,
            claim_token, lease_until_ms, completed_at_ms FROM deliveries ORDER BY target_id"""),
            (("first", "succeeded", 1, "remote-1", None, None, self.now),
             ("second", "retry", 1, None, None, None, None)))
        self.assertEqual(self.rows("SELECT outcome FROM delivery_attempts ORDER BY id"),
                         (("success",), ("retry",)))
        self.assertNotIn("https://secret", str(self.state()))
        self.assertEqual(self.rows("SELECT status, route_attempts FROM incoming_events"),
                         (("routed", 0),))

    async def test_changes_nothing_when_completion_is_repeated(self) -> None:
        """Given one completed claim; When completed again; Then preserve every durable row."""
        claim = await self.claim()
        await self.repository.finish_success(claim, SendResult(remote_message_id="first"))
        before = self.state()

        changed = await self.repository.finish_success(claim, SendResult(remote_message_id="later"))

        self.assertFalse(changed)
        self.assertEqual(self.state(), before)

    async def test_accepts_current_token_when_lease_has_expired_without_recovery(self) -> None:
        """Given an expired but still current token; When finishing; Then accept its result."""
        claim = await self.claim()
        self.now += 120_001

        changed = await self.repository.finish_success(claim, SendResult())

        self.assertTrue(changed)
        self.assertEqual(self.scalar("SELECT status FROM deliveries WHERE target_id='first'"),
                         "succeeded")

    async def test_ignores_caller_ordinals_when_finishing_current_claim(self) -> None:
        """Given forged ordinal metadata; When failing; Then use the database cycle and token."""
        claim = replace(await self.claim(), attempt_no=999, cycle_attempt_no=999)

        changed = await self.repository.finish_failure(claim, SendError("transient"))

        self.assertTrue(changed)
        self.assertEqual(self.rows("""SELECT status, attempts, next_attempt_at_ms
            FROM deliveries WHERE target_id='first'"""), (("retry", 1, self.now + 2000),))
        self.assertEqual(self.rows("SELECT attempt_no, outcome FROM delivery_attempts"),
                         ((1, "retry"),))

    async def test_persists_fixed_failures_when_each_category_is_recorded(self) -> None:
        """Given all four send categories; When recording; Then persist safe category outcomes."""
        cases: tuple[tuple[SendErrorCategory, str, int | None], ...] = (
            ("transient", "retry", 2000), ("rate_limited", "retry", 1234),
            ("permanent", "dead", None), ("unknown", "unknown", 2000),
        )
        await self.seed(tuple(intent(category) for category, _, _ in cases), "categories")
        for category, outcome, delay in cases:
            with self.subTest(category=category):
                claim = await self.claim(category)
                error = SendError(category, 1.2349)
                error.args = ("https://secret/token payload /private/database",)

                self.assertTrue(await self.repository.finish_failure(claim, error))

                self.assertEqual(self.rows("SELECT outcome, error_code, error_summary "
                    f"FROM delivery_attempts WHERE delivery_id='{claim.request.delivery_id}'"),
                    ((outcome, error.code, delivery_error_summary(error.code)),))
                if delay is not None:
                    self.assertEqual(self.scalar("SELECT next_attempt_at_ms FROM deliveries "
                        f"WHERE id='{claim.request.delivery_id}'"), self.now + delay)
        self.assertNotIn("https://secret", str(self.state()))
        self.assertEqual(self.rows("SELECT origin_kind, reason_code, state FROM dead_letters"),
                         (("delivery", "send_permanent", "open"),))

    async def test_caps_before_jitter_when_exponential_delay_reaches_the_cap(self) -> None:
        """Given a two-second cap; When jitter is high; Then retain cap-before-jitter behavior."""
        self.policy = DeliveryRetryPolicy(max_delay_seconds=2)
        self.jitter = 1.2
        self.repository = await self.open_repository()
        claim = await self.claim()

        await self.repository.finish_failure(claim, SendError("transient", 9999))

        self.assertEqual(self.scalar("SELECT next_attempt_at_ms FROM deliveries "
                                     "WHERE target_id='first'"), self.now + 2400)

    async def test_caps_without_jitter_when_rate_limit_has_trusted_retry_after(self) -> None:
        """Given bounded Retry-After; When rate limited; Then cap it without applying jitter."""
        self.policy = DeliveryRetryPolicy(max_delay_seconds=2)
        self.jitter = 0.8
        self.repository = await self.open_repository()
        claim = await self.claim()

        await self.repository.finish_failure(claim, SendError("rate_limited", 9999))

        self.assertEqual(self.scalar("SELECT next_attempt_at_ms FROM deliveries "
                                     "WHERE target_id='first'"), self.now + 2000)

    async def test_floors_milliseconds_when_jitter_produces_a_fraction(self) -> None:
        """Given fractional jitter; When retrying; Then floor the durable millisecond delay."""
        self.jitter = 1.00049
        claim = await self.claim()

        await self.repository.finish_failure(claim, SendError("transient"))

        self.assertEqual(self.scalar("SELECT next_attempt_at_ms FROM deliveries "
                                     "WHERE target_id='first'"), self.now + 2000)

    async def test_revalidates_error_when_mutable_fields_become_incompatible(self) -> None:
        """Given a mutated error; When finishing; Then reject before changing durable state."""
        claim = await self.claim()
        error = SendError("transient")
        error.code = "secret_missing"
        before = self.state()

        with self.assertRaises(ValueConstraintError):
            await self.repository.finish_failure(claim, error)

        self.assertEqual(self.state(), before)

    async def test_keeps_unknown_history_when_sixth_unknown_result_is_terminal(self) -> None:
        """Given six uncertain attempts; When the budget ends; Then retain unknown history."""
        for _ in range(6):
            claim = await self.claim()
            await self.repository.finish_failure(claim, SendError("unknown"))
            self.now += 100_000

        self.assertEqual(self.rows(
            "SELECT status, attempts FROM deliveries WHERE target_id='first'"), (("dead", 6),))
        self.assertEqual(self.rows("SELECT attempt_no, outcome FROM delivery_attempts ORDER BY id"),
                         tuple((ordinal, "unknown") for ordinal in range(1, 7)))
        self.assertEqual(self.rows("SELECT origin_id, reason_code FROM dead_letters"),
                         ((claim.request.delivery_id, "send_unknown"),))
