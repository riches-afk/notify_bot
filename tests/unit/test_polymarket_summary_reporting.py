from collections.abc import Callable
from dataclasses import FrozenInstanceError
from functools import partial
from unittest import TestCase

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningDetail
from relay_engine.domain.runtime_status import SourceStatus


class SummaryReportingValueTests(TestCase):
    def test_rejects_private_values_when_fixed_categories_are_required(self) -> None:
        """Given private category text; When constructing; Then reject without echoing it."""
        create: Callable[..., SummaryShorteningDetail] = partial(
            SummaryShorteningDetail, stage="json", failure_code="invalid_json",
        )
        for field in ("stage", "failure_code", "field", "code", "stop_reason", "last_error_code"):
            # When
            with self.subTest(field=field), self.assertRaises(ValueConstraintError) as raised:
                create(**{field: "https://private.invalid/unknown-key-canary"})

            # Then
            self.assertNotIn("private", str(raised.exception))
            self.assertNotIn("unknown-key-canary", str(raised.exception))

    def test_rejects_unbounded_values_when_measurements_cross_safe_limits(self) -> None:
        """Given invalid measurements; When constructing; Then refuse coercion or bloat."""
        create: Callable[..., SummaryShorteningDetail] = partial(
            SummaryShorteningDetail, stage="label", failure_code="invalid_label", parent_slot=1,
        )
        cases = {
            "parent_slot": (0, 101, True, 1.0), "child_slot": (0, 4, True, 1.0),
            "duration_ms": (-1, True, 1.0, 2**63), "parent_count": (-1, 11, True),
            "child_count": (-1, 31, True), "input_bytes": (-1, True, 2**63),
            "reply_bytes": (-1, True, 2**63), "json_line": (0, -1, True, 2**63),
            "json_column": (0, -1, True, 2**63), "status_code": (99, 600, True, 429.0),
            "attempts": (-1, True, 2**63), "retryable": (0, 1, "yes"),
            "retry_after_seconds": (-1, True, "1", float("inf"), float("nan")),
        }
        for field, values in cases.items():
            for value in values:
                # When / Then
                with (self.subTest(field=field, value=value),
                      self.assertRaises(ValueConstraintError)):
                    create(**{field: value})

    def test_keeps_slots_distinct_when_bounds_and_missing_observations_are_valid(self) -> None:
        """Given display positions; When composing detail; Then preserve slots and nulls."""
        # When
        detail = SummaryShorteningDetail(
            stage="label", failure_code="label_expanded", field="label", parent_slot=100,
            child_slot=3, duration_ms=0, parent_count=10, child_count=30, input_bytes=0,
            reply_bytes=65537, attempts=0, retryable=False, retry_after_seconds=0,
        )

        # Then
        self.assertEqual((detail.parent_slot, detail.child_slot, detail.status_code, detail.code),
                         (100, 3, None, None))
        for name in ("field", "parent_slot"):
            with self.assertRaises(FrozenInstanceError):
                setattr(detail, name, None)

    def test_rejects_child_location_when_parent_display_slot_is_absent(self) -> None:
        """Given a child location; When its parent is unknown; Then reject ambiguous context."""
        # When / Then
        with self.assertRaises(ValueConstraintError):
            SummaryShorteningDetail(stage="label", failure_code="invalid_label", child_slot=1)

    def test_requires_exclusive_detail_when_summary_fallback_is_constructed(self) -> None:
        """Given report variants; When context is missing or mixed; Then reject it safely."""
        detail = SummaryShorteningDetail(stage="render", failure_code="render_limit")
        cases: tuple[Callable[[], PollingReport], ...] = (
            lambda: PollingReport("top10", "summary_shortening_fallback"),
            lambda: PollingReport("top10", "summary_shortening_fallback", detail=detail,
                                  reason="limit"),
            lambda: PollingReport("top10", "summary_shortening_fallback", detail=detail, backlog=0),
            lambda: PollingReport("top10", "summary_shortening_fallback", detail=detail,
                                  parent_ordinal=1),
            lambda: PollingReport("top10", "poll_ok", detail=detail),
            lambda: PollingReport("top10", "parent_parse_fallback", detail=detail,
                                  parent_ordinal=1),
        )
        for create in cases:
            # When / Then
            with self.assertRaises(ValueConstraintError):
                create()


class SummaryReportingTelemetryTests(TestCase):
    def test_preserves_metrics_and_success_when_summary_falls_back(self) -> None:
        """Given absent/prior success; When fallback arrives; Then do not count a fetch outcome."""
        now = 10
        telemetry = InMemoryTelemetry(("top10", "fresh"), clock=lambda: now)
        telemetry.emit(PollingReport("top10", "poll_ok"))
        before = telemetry.metric_counts()
        now = 99
        reports = tuple(PollingReport(source, "summary_shortening_fallback",
                                     detail=SummaryShorteningDetail(
                                         stage="call", failure_code="call_timeout",
                                     )) for source in ("top10", "fresh"))

        # When
        for report in reports:
            telemetry.emit(report)

        # Then
        self.assertEqual(telemetry.metric_counts(), before)
        self.assertEqual(telemetry.sample(100).sources,
                         (SourceStatus("top10", 10), SourceStatus("fresh", None)))
        self.assertEqual(telemetry.drain_records(), (PollingReport("top10", "poll_ok"), *reports))

    def test_marks_success_when_original_commit_later_reports_poll_ok(self) -> None:
        """Given fallback detail; When the original commits; Then count its ordinary poll_ok."""
        telemetry = InMemoryTelemetry(("top10",), clock=lambda: 99)
        telemetry.emit(PollingReport("top10", "summary_shortening_fallback",
                                     detail=SummaryShorteningDetail(
                                         stage="reply", failure_code="incomplete_reply",
                                     )))

        # When
        telemetry.emit(PollingReport("top10", "poll_ok"))

        # Then
        counts = dict(telemetry.metric_counts())
        self.assertEqual(
            (counts["source_fetch_success_total"], counts["source_fetch_errors_total"]), (1, 0),
        )
        self.assertEqual(telemetry.sample(100).sources, (SourceStatus("top10", 99),))
