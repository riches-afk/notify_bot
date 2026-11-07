from dataclasses import FrozenInstanceError, fields
from unittest import TestCase

from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.errors import ValueConstraintError


class DeliveryRetryTests(TestCase):
    def test_doubles_delay_when_cycle_attempts_accumulate(self) -> None:
        """Given default policy; When attempts increase; Then double to a capped six-try budget."""
        policy = DeliveryRetryPolicy()

        delays = tuple(policy.delay_ms(attempt, 1.0) for attempt in range(1, 14))

        self.assertEqual(policy.max_attempts, 6)
        self.assertEqual(delays, (
            2000, 4000, 8000, 16000, 32000, 64000, 128000, 256000,
            512000, 1024000, 2048000, 3600000, 3600000,
        ))

    def test_caps_before_jitter_when_exponential_delay_exceeds_cap(self) -> None:
        """Given a non-power-of-two cap; When applying jitter; Then jitter the capped delay."""
        policy = DeliveryRetryPolicy(base_delay_seconds=3, max_delay_seconds=10)
        cases = ((1, 0.8, 2400), (2, 1.2, 7200), (3, 0.8, 8000), (3, 1.2, 12000))

        for attempt, jitter, expected in cases:
            with self.subTest(attempt=attempt, jitter=jitter):
                delay = policy.delay_ms(attempt, jitter)

                self.assertEqual(delay, expected)

    def test_floors_delay_when_jitter_produces_fractional_milliseconds(self) -> None:
        """Given fractional milliseconds; When computing backoff; Then round down."""
        policy = DeliveryRetryPolicy(base_delay_seconds=3)

        delay = policy.delay_ms(1, 0.8003)

        self.assertEqual(delay, 2400)

    def test_saturates_promptly_when_cycle_attempt_is_extremely_large(self) -> None:
        """Given a huge attempt; When computing delay; Then saturate without exponentiation."""
        policy = DeliveryRetryPolicy()

        delay = policy.delay_ms(10**100, 1.2)

        self.assertEqual(delay, 4320000)

    def test_uses_retry_after_without_jitter_when_trusted_delay_is_supplied(self) -> None:
        """Given trusted Retry-After; When computing delay; Then override backoff without jitter."""
        policy = DeliveryRetryPolicy()
        cases = ((0.0, 0), (1.2349, 1234), (7200.0, 3600000))

        for retry_after, expected in cases:
            for jitter in (0.8, 1.2):
                with self.subTest(retry_after=retry_after, jitter=jitter):
                    delay = policy.delay_ms(5, jitter, retry_after_seconds=retry_after)

                    self.assertEqual(delay, expected)

    def test_uses_configured_cap_when_retry_after_exceeds_policy_limit(self) -> None:
        """Given a configured retry cap; When Retry-After exceeds it; Then bound the override."""
        policy = DeliveryRetryPolicy(1, 3, 10)

        delay = policy.delay_ms(1, 1.2, retry_after_seconds=20.0)

        self.assertEqual(delay, 10000)

    def test_rejects_policy_when_budget_or_delays_are_invalid(self) -> None:
        """Given nonpositive or reversed settings; When building policy; Then reject them."""
        cases = ((0, 2, 3600), (-1, 2, 3600), (6, 0, 3600), (6, -1, 3600),
                 (6, 2, 0), (6, 2, -1), (6, 5, 4))

        for attempts, base, cap in cases:
            with (
                self.subTest(settings=(attempts, base, cap)),
                self.assertRaises(ValueConstraintError),
            ):
                DeliveryRetryPolicy(attempts, base, cap)

    def test_rejects_delay_when_cycle_attempt_or_jitter_is_invalid(self) -> None:
        """Given invalid attempt/jitter values; When scheduling; Then reject them."""
        policy = DeliveryRetryPolicy()
        cases = ((0, 1.0), (-1, 1.0), (1, 0.7999), (1, 1.2001),
                 (1, float("nan")), (1, float("inf")), (1, float("-inf")))

        for attempt, jitter in cases:
            with (
                self.subTest(attempt=attempt, jitter=jitter),
                self.assertRaises(ValueConstraintError),
            ):
                policy.delay_ms(attempt, jitter)

    def test_rejects_delay_when_retry_after_is_negative_or_nonfinite(self) -> None:
        """Given an unsafe trusted delay; When scheduling; Then reject it before persistence."""
        policy = DeliveryRetryPolicy()

        for delay in (-0.1, float("nan"), float("inf"), float("-inf")):
            with self.subTest(delay=delay), self.assertRaises(ValueConstraintError):
                policy.delay_ms(1, 1.0, retry_after_seconds=delay)

    def test_rejects_assignment_when_policy_is_frozen(self) -> None:
        """Given a policy; When changing its attempt budget; Then retain immutable settings."""
        policy = DeliveryRetryPolicy()

        with self.assertRaises(FrozenInstanceError):
            setattr(policy, fields(policy)[0].name, 10)
