from dataclasses import FrozenInstanceError, fields, replace
from inspect import Parameter, iscoroutinefunction, signature
from typing import get_type_hints
from unittest import TestCase

from relay_engine.contracts.dlq import DlqAdministrator, DlqReader
from relay_engine.domain.dlq import (
    DeadLetterDetail,
    DeadLetterSummary,
    DeliveryAttemptView,
    DeliveryRequeueContext,
    RequeueContext,
    RequeueRequest,
    RequeueResult,
    RoutingRequeueContext,
)
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import DeliveryRequest, TextContent


def delivery_summary() -> DeadLetterSummary:
    return DeadLetterSummary(
        id="letter", origin_kind="delivery", origin_id="delivery", reason_code="send_timeout",
        created_at_ms=100, requeued_at_ms=None, requeue_count=0, state="open",
    )


class DeadLetterViewTests(TestCase):
    def test_uses_fixed_summary_when_dead_letter_is_rendered(self) -> None:
        """Given a dead-letter reason; When rendering its view; Then use a fixed safe summary."""
        summary = delivery_summary()

        rendered = summary.error_summary

        self.assertEqual(rendered, "delivery timed out; outcome is unknown")
        self.assertNotIn("request", {item.name for item in fields(summary)})

    def test_rejects_reason_when_it_belongs_to_the_other_origin(self) -> None:
        """Given a routing-only code; When describing delivery failure; Then reject the mismatch."""
        summary = delivery_summary()

        with self.assertRaises(ValueConstraintError):
            replace(summary, reason_code="processor_failed")

    def test_retains_unknown_when_terminal_delivery_has_uncertain_attempt(self) -> None:
        """Given an uncertain final attempt; When showing a dead delivery; Then preserve unknown."""
        attempt = DeliveryAttemptView(9, 90, 100, "unknown", "lease_expired")

        detail = DeadLetterDetail(delivery_summary(), "dead", None, (attempt,), 9)

        self.assertEqual(detail.attempts[0].outcome, "unknown")
        self.assertEqual(detail.omitted_attempts, 8)
        self.assertTrue(detail.attempts_truncated)
        self.assertEqual(attempt.error_summary, "delivery lease expired; outcome is unknown")
        self.assertTrue({item.name for item in fields(attempt)}.isdisjoint({
            "claim_token", "request", "destination", "content", "url",
        }))

    def test_shows_absent_origin_when_polymorphic_origin_is_missing(self) -> None:
        """Given an orphan dead letter; When constructing detail; Then retain absent status."""
        summary = delivery_summary()

        detail = DeadLetterDetail(summary, None, None, (), 0)

        self.assertIsNone(detail.origin_status)
        self.assertFalse(detail.attempts_truncated)

    def test_reports_route_count_when_no_routing_history_table_exists(self) -> None:
        """Given a routing dead letter; When showing detail; Then expose its count, not history."""
        summary = replace(
            delivery_summary(), origin_kind="routing", origin_id="event",
            reason_code="plugin_missing",
        )

        detail = DeadLetterDetail(summary, "dead", 3, (), 0)

        self.assertEqual(detail.route_attempts, 3)
        self.assertEqual(detail.attempts, ())
        self.assertEqual(summary.error_summary, "routing snapshot references an unavailable plugin")

    def test_rejects_detail_when_attempt_window_exceeds_bound_or_total(self) -> None:
        """Given excessive attempt windows; When showing detail; Then reject them."""
        attempts = tuple(
            DeliveryAttemptView(number, 0, None, "started") for number in range(101, 0, -1)
        )

        for window, total in ((attempts, 101), (attempts[:2], 1), ((), -1)):
            with self.subTest(count=len(window)), self.assertRaises(ValueConstraintError):
                DeadLetterDetail(delivery_summary(), "dead", None, window, total)

    def test_accepts_full_window_when_latest_hundred_attempts_are_visible(self) -> None:
        """Given a hundred latest attempts; When showing detail; Then report the omitted history."""
        attempts = tuple(
            DeliveryAttemptView(number, 0, None, "started") for number in range(150, 50, -1)
        )

        detail = DeadLetterDetail(delivery_summary(), "dead", None, attempts, 150)

        self.assertEqual(detail.omitted_attempts, 50)
        self.assertEqual(detail.attempts[0].attempt_no, 150)

    def test_rejects_attempt_when_ordinal_or_timestamps_are_invalid(self) -> None:
        """Given invalid attempt values; When constructing a safe view; Then reject them."""
        for ordinal, started, finished in ((0, 0, None), (1, -1, None), (1, 2, 1)):
            with self.subTest(ordinal=ordinal), self.assertRaises(ValueConstraintError):
                DeliveryAttemptView(ordinal, started, finished, "unknown")

    def test_rejects_summary_when_identity_or_audit_timestamps_are_invalid(self) -> None:
        """Given invalid audit values; When describing a dead letter; Then reject them."""
        summary = delivery_summary()

        for invalid in ("", " "):
            with self.subTest(identity=invalid), self.assertRaises(ValueConstraintError):
                replace(summary, id=invalid)
        with self.assertRaises(ValueConstraintError):
            replace(summary, created_at_ms=-1)
        with self.assertRaises(ValueConstraintError):
            replace(summary, requeued_at_ms=99)
        with self.assertRaises(ValueConstraintError):
            replace(summary, requeue_count=-1)


class RequeueValueTests(TestCase):
    def test_retains_historical_preflight_when_context_has_delivery_origin(self) -> None:
        """Given persisted delivery identity; When reading context; Then retain preflight data."""
        request = DeliveryRequest(
            delivery_id="delivery", event_id="event", route_id="route", target_id="target",
            destination={"url_env": "DESTINATION"}, content=TextContent(text="private payload"),
        )
        snapshot = RoutingSnapshot("a" * 64, "invalid historical snapshot bytes")

        context = DeliveryRequeueContext(
            dead_letter_id="letter", dead_letter_state="open", origin_id="delivery",
            origin_status="dead", config_hash="a" * 64, snapshot=snapshot,
            client_id="persisted-client", request=request,
        )

        self.assertEqual(context.kind, "delivery")
        self.assertIs(context.snapshot, snapshot)
        self.assertEqual(context.client_id, "persisted-client")
        self.assertEqual(context.request, request)

    def test_retains_missing_snapshot_when_context_has_routing_origin(self) -> None:
        """Given an unavailable snapshot; When reading routing context; Then retain None."""
        context = RoutingRequeueContext(
            dead_letter_id="letter", dead_letter_state="open", origin_id="event",
            origin_status="dead", config_hash="a" * 64, snapshot=None,
        )

        self.assertEqual(context.kind, "routing")
        self.assertIsNone(context.snapshot)

    def test_rejects_request_when_cas_identity_or_hash_is_invalid(self) -> None:
        """Given unsafe requeue CAS inputs; When constructing a request; Then reject them."""
        request = RequeueRequest("letter", "delivery", "delivery", "a" * 64)

        for invalid in ("", " "):
            with self.subTest(identity=invalid):
                with self.assertRaises(ValueConstraintError):
                    replace(request, dead_letter_id=invalid)
                with self.assertRaises(ValueConstraintError):
                    replace(request, origin_id=invalid)
        for config_hash in ("", "a" * 63, "A" * 64, "g" * 64):
            with self.subTest(hash=config_hash), self.assertRaises(ValueConstraintError):
                replace(request, config_hash=config_hash)

    def test_rejects_assignment_when_admin_values_are_frozen(self) -> None:
        """Given admin values; When assigning fields; Then retain immutable slotted DTOs."""
        values = (
            delivery_summary(), DeliveryAttemptView(1, 0, None, "started"),
            DeadLetterDetail(delivery_summary(), "dead", None, (), 0),
            RequeueRequest("letter", "delivery", "delivery", "a" * 64),
            RoutingRequeueContext(
                dead_letter_id="letter", dead_letter_state="open", origin_id="event",
                origin_status="dead", config_hash="a" * 64, snapshot=None,
            ),
        )

        for value in values:
            with self.subTest(value=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, fields(value)[0].name, None)
            self.assertFalse(hasattr(value, "__dict__"))


class DlqPortTests(TestCase):
    def test_separates_mutation_when_reader_port_is_inspected(self) -> None:
        """Given read-only and mutation ports; When inspecting them; Then preserve the boundary."""
        cases = (
            (DlqReader.list_dead_letters, {"limit": int, "return": tuple[DeadLetterSummary, ...]}),
            (DlqReader.show_dead_letter,
             {"dead_letter_id": str, "return": DeadLetterDetail | None}),
            (DlqAdministrator.read_requeue_context,
             {"dead_letter_id": str, "return": RequeueContext | None}),
            (DlqAdministrator.requeue, {"request": RequeueRequest, "return": RequeueResult}),
        )

        for method, expected in cases:
            with self.subTest(method=method.__name__):
                self.assertEqual(get_type_hints(method), expected)
                self.assertTrue(iscoroutinefunction(method))
        self.assertFalse(hasattr(DlqReader, "requeue"))
        self.assertFalse(hasattr(DlqAdministrator, "list_dead_letters"))
        parameter = signature(DlqReader.list_dead_letters).parameters["limit"]
        self.assertEqual(parameter.kind, Parameter.KEYWORD_ONLY)
