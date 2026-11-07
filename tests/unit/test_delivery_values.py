from dataclasses import FrozenInstanceError, fields
from inspect import Parameter, iscoroutinefunction, signature
from typing import get_type_hints
from unittest import TestCase

from relay_engine.contracts.repository import DeliveryRepository, DurableInboxRepository
from relay_engine.domain.delivery_errors import (
    DeliveryErrorCode,
    delivery_error_summary,
)
from relay_engine.domain.errors import SendError, SendErrorCategory, ValueConstraintError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import DeliveryRequest, SendResult, TextContent
from relay_engine.domain.repository import (
    CandidateQuery,
    ClaimQuery,
    DeliveryCandidate,
    DeliveryClaim,
)


def delivery_request() -> DeliveryRequest:
    return DeliveryRequest(
        delivery_id="delivery", event_id="event", route_id="route", target_id="target",
        destination={"url_env": "DESTINATION"}, content=TextContent(text="private payload"),
    )


class DeliveryErrorTests(TestCase):
    def test_derives_code_when_legacy_positional_constructor_is_used(self) -> None:
        """Given legacy categories; When constructing errors; Then derive stable reason codes."""
        cases: tuple[tuple[SendErrorCategory, DeliveryErrorCode], ...] = (
            ("transient", "send_transient"), ("rate_limited", "send_rate_limited"),
            ("permanent", "send_permanent"), ("unknown", "send_unknown"),
        )

        for category, expected in cases:
            with self.subTest(category=category):
                error = SendError(category, 0.5)

                self.assertEqual((error.code, error.retry_after_seconds), (expected, 0.5))

    def test_preserves_uncertainty_when_specific_unknown_reason_is_used(self) -> None:
        """Given uncertain send reasons; When constructing errors; Then retain unknown category."""
        codes: tuple[DeliveryErrorCode, ...] = (
            "send_timeout", "send_cancelled", "send_not_started", "lease_expired",
        )

        for code in codes:
            with self.subTest(code=code):
                error = SendError("unknown", code=code)

                self.assertEqual(error.code, code)
                self.assertEqual(error.category, "unknown")

    def test_accepts_preflight_reason_when_failure_is_permanent(self) -> None:
        """Given permanent preflight failures; When constructing errors; Then retain safe codes."""
        codes: tuple[DeliveryErrorCode, ...] = (
            "secret_missing", "destination_invalid", "snapshot_incompatible",
            "client_unavailable", "client_incompatible",
        )

        for code in codes:
            with self.subTest(code=code):
                error = SendError("permanent", code=code)

                self.assertEqual(error.code, code)

    def test_rejects_code_when_category_is_incompatible(self) -> None:
        """Given a conflicting code/category; When constructing an error; Then reject it."""
        cases: tuple[tuple[SendErrorCategory, DeliveryErrorCode], ...] = (
            ("transient", "send_timeout"), ("permanent", "lease_expired"),
            ("unknown", "secret_missing"), ("rate_limited", "send_transient"),
        )

        for category, code in cases:
            with self.subTest(code=code), self.assertRaises(ValueConstraintError):
                SendError(category, code=code)

    def test_rejects_retry_after_when_negative_or_nonfinite(self) -> None:
        """Given unsafe Retry-After values; When constructing errors; Then reject each value."""
        for delay in (-0.1, float("nan"), float("inf"), float("-inf")):
            with self.subTest(delay=delay), self.assertRaises(ValueConstraintError):
                SendError("rate_limited", delay)

    def test_excludes_private_context_when_error_is_formatted(self) -> None:
        """Given private cause and args; When formatting; Then expose only fixed safe summaries."""
        error = SendError("unknown", code="send_timeout")
        error.args = ("https://private.example/token payload",)
        error.__cause__ = ValueError("private credentials")

        summary = str(error)

        self.assertEqual(summary, "delivery failed: unknown")
        self.assertEqual(
            delivery_error_summary(error.code), "delivery timed out; outcome is unknown"
        )


class DeliveryQueryTests(TestCase):
    def test_retains_identity_when_claim_separates_cycle_and_lifetime_attempts(self) -> None:
        """Given a requeued delivery; When claiming; Then keep the lifetime ordinal independent."""
        request = delivery_request()

        claim = DeliveryClaim(request, "token", 9, "client", "a" * 64, 1)
        candidate = DeliveryCandidate(request, "client", "a" * 64)

        self.assertEqual((claim.attempt_no, claim.cycle_attempt_no), (9, 1))
        self.assertEqual((claim.client_id, claim.config_hash), ("client", "a" * 64))
        self.assertEqual(candidate.request, request)
        self.assertNotIn("claim_token", DeliveryRequest.model_fields)
        self.assertNotIn("client_id", DeliveryRequest.model_fields)

    def test_preserves_filters_when_queries_are_valid(self) -> None:
        """Given exact IDs and exclusions; When building queries; Then retain explicit selection."""
        claim = ClaimQuery(0, 1, 1000, ("delivery",))
        candidate = CandidateQuery(0, 1, ("client",), ("target",), ("delivery",))

        self.assertEqual(claim.delivery_ids, ("delivery",))
        self.assertEqual(candidate.excluded_client_ids, ("client",))
        self.assertEqual(candidate.excluded_target_ids, ("target",))
        self.assertEqual(candidate.excluded_delivery_ids, ("delivery",))

    def test_rejects_query_when_timestamp_lease_or_limit_is_invalid(self) -> None:
        """Given invalid public scan bounds; When building queries; Then reject unsafe scans."""
        for now, lease, limit in ((-1, 1, 1), (0, 0, 1), (0, -1, 1), (0, 1, 0), (0, 1, 1001)):
            with self.subTest(claim=(now, lease, limit)), self.assertRaises(ValueConstraintError):
                ClaimQuery(now, lease, limit)
        for now, limit in ((-1, 1), (0, 0), (0, 1001)):
            with self.subTest(candidate=(now, limit)), self.assertRaises(ValueConstraintError):
                CandidateQuery(now, limit)

    def test_rejects_query_when_identity_filters_are_empty_or_duplicate(self) -> None:
        """Given ambiguous filters; When building queries; Then reject empty or duplicate IDs."""
        for ids in (("",), (" ",), ("delivery", "delivery")):
            with self.subTest(ids=ids):
                with self.assertRaises(ValueConstraintError):
                    ClaimQuery(0, 1, 1, ids)
                for position in range(3):
                    exclusions: list[tuple[str, ...]] = [(), (), ()]
                    exclusions[position] = ids
                    with self.assertRaises(ValueConstraintError):
                        CandidateQuery(0, 1, *exclusions)
        with self.assertRaises(ValueConstraintError):
            ClaimQuery(0, 1, 1, ())

    def test_rejects_assignment_when_repository_values_are_frozen(self) -> None:
        """Given repository values; When changing fields; Then retain frozen slotted envelopes."""
        request = delivery_request()
        values = (
            DeliveryCandidate(request, "client", "a" * 64),
            DeliveryClaim(request, "token", 2, "client", "a" * 64, 1),
            ClaimQuery(0, 1, 1), CandidateQuery(0, 1),
        )

        for value in values:
            with self.subTest(value=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, fields(value)[0].name, None)
            self.assertFalse(hasattr(value, "__dict__"))


class DeliveryPortTests(TestCase):
    def test_exposes_typed_boundaries_when_delivery_port_is_inspected(self) -> None:
        """Given the delivery port; When resolving annotations; Then expose only typed values."""
        cases = (
            (DeliveryRepository.list_due_candidates,
             {"query": CandidateQuery, "return": tuple[DeliveryCandidate, ...]}),
            (DeliveryRepository.read_snapshot_for_delivery,
             {"config_hash": str, "return": RoutingSnapshot | None}),
            (DeliveryRepository.claim_due,
             {"query": ClaimQuery, "return": tuple[DeliveryClaim, ...]}),
            (DeliveryRepository.finish_success,
             {"claim": DeliveryClaim, "result": SendResult, "return": bool}),
            (DeliveryRepository.finish_failure,
             {"claim": DeliveryClaim, "error": SendError, "return": bool}),
            (DeliveryRepository.reject_delivery,
             {"candidate": DeliveryCandidate, "error": SendError, "return": bool}),
            (DeliveryRepository.release_unstarted, {"claim": DeliveryClaim, "return": bool}),
        )

        for method, expected in cases:
            with self.subTest(method=method.__name__):
                self.assertEqual(get_type_hints(method), expected)
                self.assertTrue(iscoroutinefunction(method))
        self.assertFalse(hasattr(DurableInboxRepository, "claim_due"))

    def test_bounds_recovery_when_recovery_port_is_inspected(self) -> None:
        """Given recovery; When inspecting its port; Then retain bounded exclusion-aware scans."""
        parameters = signature(DeliveryRepository.recover_expired_claims).parameters

        self.assertEqual(tuple(parameters), ("self", "now_ms", "limit", "excluded_delivery_ids"))
        self.assertEqual(parameters["limit"].default, 1000)
        self.assertEqual(parameters["limit"].kind, Parameter.KEYWORD_ONLY)
        self.assertEqual(parameters["excluded_delivery_ids"].default, ())
