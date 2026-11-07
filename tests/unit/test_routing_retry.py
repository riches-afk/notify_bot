from dataclasses import FrozenInstanceError, fields
from unittest import TestCase

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.routing_retry import RoutingRetryPolicy


class RoutingRetryTests(TestCase):
    def test_schedules_backoff_when_failures_accumulate(self) -> None:
        """Given default settings; When failures increase; Then double delays in milliseconds."""
        policy = RoutingRetryPolicy()

        delays = tuple(policy.delay_ms(count, 1.0) for count in range(1, 14))

        self.assertEqual(
            delays,
            (2000, 4000, 8000, 16000, 32000, 64000, 128000, 256000,
             512000, 1024000, 2048000, 3600000, 3600000),
        )
        self.assertEqual(policy.max_attempts, 3)

    def test_applies_jitter_after_cap_when_delay_exceeds_maximum(self) -> None:
        """Given a non-power-of-two cap; When jitter applies; Then cap seconds before jitter."""
        policy = RoutingRetryPolicy(base_delay_seconds=3, max_delay_seconds=10)
        cases = ((1, 0.8, 2400), (2, 1.2, 7200), (3, 0.8, 8000), (3, 1.2, 12000))

        for count, jitter, expected in cases:
            with self.subTest(count=count, jitter=jitter):
                delay = policy.delay_ms(count, jitter)

                self.assertEqual(delay, expected)

    def test_floors_milliseconds_when_jitter_produces_fraction(self) -> None:
        """Given fractional milliseconds; When computing a delay; Then round down, not nearest."""
        policy = RoutingRetryPolicy(base_delay_seconds=3)

        delay = policy.delay_ms(1, 0.8003)

        self.assertEqual(delay, 2400)

    def test_caps_promptly_when_failure_count_is_extremely_large(self) -> None:
        """Given an enormous count; When already capped; Then avoid constructing its exponential."""
        policy = RoutingRetryPolicy()

        delay = policy.delay_ms(10**100, 1.0)

        self.assertEqual(delay, 3600000)

    def test_keeps_attempt_budget_when_policy_is_configured(self) -> None:
        """Given custom exhaustion settings; When constructing policy; Then preserve the budget."""
        for attempts in (1, 5):
            with self.subTest(attempts=attempts):
                policy = RoutingRetryPolicy(attempts, 7, 7)

                self.assertEqual(policy.max_attempts, attempts)
                self.assertEqual(policy.delay_ms(1, 1.2), 8400)

    def test_rejects_policy_when_limits_are_nonpositive_or_unordered(self) -> None:
        """Given invalid budgets/delays; When constructing policy; Then reject each boundary."""
        cases = ((0, 2, 3600), (-1, 2, 3600), (3, 0, 3600), (3, -1, 3600),
                 (3, 2, 0), (3, 2, -1), (3, 5, 4))

        for attempts, base, cap in cases:
            with (
                self.subTest(settings=(attempts, base, cap)),
                self.assertRaises(ValueConstraintError),
            ):
                RoutingRetryPolicy(attempts, base, cap)

    def test_rejects_delay_when_failure_count_or_jitter_is_out_of_range(self) -> None:
        """Given invalid inputs; When scheduling; Then reject zero count and invalid jitter."""
        policy = RoutingRetryPolicy()
        cases = ((0, 1.0), (-1, 1.0), (1, 0.7999), (1, 1.2001),
                 (1, float("nan")), (1, float("inf")), (1, float("-inf")))

        for count, jitter in cases:
            with self.subTest(count=count, jitter=jitter), self.assertRaises(ValueConstraintError):
                policy.delay_ms(count, jitter)

    def test_rejects_assignment_when_retry_policy_is_frozen(self) -> None:
        """Given a retry policy; When changing its budget; Then preserve immutable settings."""
        policy = RoutingRetryPolicy()

        with self.assertRaises(FrozenInstanceError):
            setattr(policy, fields(policy)[0].name, 9)
