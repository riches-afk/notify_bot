from dataclasses import dataclass
from unittest import TestCase
from unittest.mock import Mock

from relay_engine.application.diagnostics import BufferedDiagnostics, NullDiagnostics
from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.domain import diagnostics as diagnostic_values
from relay_engine.domain.diagnostics import (
    DiagnosticCorrelation,
    DiagnosticMeasurements,
    LifecycleDetail,
    RoutingDetail,
)
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import RepositoryOutcome
from relay_engine.infrastructure.config_schema import RouteConfig, SourceConfig, TargetConfig


@dataclass(frozen=True, slots=True)
class PrivateDetail(LifecycleDetail):
    private: str = "https://private.invalid/token-payload"

    def __str__(self) -> str:
        raise AssertionError("diagnostic stringification is forbidden")


class PrivateMetadata:
    def __repr__(self) -> str:
        raise AssertionError("metadata serialization is forbidden")

    def __str__(self) -> str:
        raise AssertionError("metadata serialization is forbidden")


class PrivateIdentifier(str):
    def __str__(self) -> str:
        raise AssertionError("identifier coercion is forbidden")


class DiagnosticsTests(TestCase):
    def test_skips_metadata_and_clocks_when_diagnostics_are_disabled(self) -> None:
        """Given disabled diagnostics; When guarded emission is attempted; Then do no work."""
        diagnostics = NullDiagnostics()
        clock = Mock(side_effect=AssertionError("clock read on disabled path"))
        metadata = Mock(side_effect=AssertionError("metadata allocated on disabled path"))

        if diagnostics.enabled:
            clock()
            diagnostics.emit(metadata())
        diagnostics.emit(PrivateDetail("running"))

        clock.assert_not_called()
        metadata.assert_not_called()
        self.assertEqual(diagnostics.drain_records(), ())
        self.assertEqual(diagnostics.dropped, 0)

    def test_captures_occurrence_when_flush_clock_advances(self) -> None:
        """Given an injected clock; When emitted before drain; Then retain occurrence and run ID."""
        clock = Mock(return_value=1234)
        diagnostics = BufferedDiagnostics("run_one", clock=clock)
        correlation = DiagnosticCorrelation(event_id="event_one", route_id="route_one")

        diagnostics.emit(RoutingDetail("processor", measurements=DiagnosticMeasurements(
            duration_ms=7, item_count=2, content_kind="text",
        )), correlation=correlation)
        clock.return_value = 9999
        records = diagnostics.drain_records()

        self.assertEqual(len(records), 1)
        self.assertEqual((records[0].timestamp_ms, records[0].run_id), (1234, "run_one"))
        self.assertEqual(records[0].correlation, correlation)
        clock.assert_called_once_with()

    def test_preserves_outcomes_when_debug_buffer_overflows(self) -> None:
        """Given one outcome; When DEBUG overflows; Then retain outcomes and count DEBUG drops."""
        telemetry = InMemoryTelemetry((), clock=lambda: 1)
        outcome = RepositoryOutcome("finish_success", 1)
        telemetry.emit(outcome)
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1)

        for _ in range(1027):
            diagnostics.emit(LifecycleDetail("running"))
        records = diagnostics.drain_records()

        self.assertEqual((len(records), diagnostics.dropped), (1024, 3))
        self.assertEqual(telemetry.drain_records(), (outcome,))
        self.assertEqual(dict(telemetry.metric_counts())["observation_records_dropped_total"], 0)
        self.assertEqual(diagnostics.dropped, 3)

    def test_drops_invalid_values_when_typed_details_are_tampered(self) -> None:
        """Given invalid runtime values; When emitted; Then drop safely before reading a clock."""
        clock = Mock(side_effect=AssertionError("invalid details must not read the clock"))
        diagnostics = BufferedDiagnostics("run", clock=clock)
        invalid = LifecycleDetail("running")
        object.__setattr__(invalid, "stage", "https://private.invalid/" + "x" * 10000)

        diagnostics.emit(invalid)

        self.assertEqual(diagnostics.drain_records(), ())
        self.assertEqual(diagnostics.dropped, 1)
        clock.assert_not_called()

    def test_strips_private_subclasses_when_records_are_buffered(self) -> None:
        """Given a private detail subclass; When emitted; Then retain only the allowlisted value."""
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1)

        diagnostics.emit(PrivateDetail("running"))
        detail = diagnostics.drain_records()[0].detail

        self.assertIs(type(detail), LifecycleDetail)

    def test_saturates_drop_count_when_overflow_continues(self) -> None:
        """Given a saturated counter; When another invalid detail arrives; Then stay bounded."""
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1)
        diagnostics._dropped = 2**63 - 1
        invalid = LifecycleDetail("running")
        object.__setattr__(invalid, "outcome", "private-arbitrary-reason")

        diagnostics.emit(invalid)

        self.assertEqual(diagnostics.dropped, 2**63 - 1)

    def test_rejects_identifiers_when_values_exceed_the_safe_id_contract(self) -> None:
        """Given unbounded/unsafe IDs; When constructing correlation; Then reject without dumps."""
        for identity in ("", "x" * 65, "https://private.invalid/auth", "header\nvalue", "\u79d8"):
            with self.subTest(length=len(identity)):
                with self.assertRaises(ValueConstraintError) as raised:
                    DiagnosticCorrelation(source_id=identity)

                self.assertEqual(str(raised.exception),
                                 "diagnostic IDs require 1..64 safe ASCII characters")

    def test_drops_arbitrary_metadata_when_typed_fields_are_replaced(self) -> None:
        """Given unsupported objects/codes; When emitted; Then reject before clock or formatting."""
        clock = Mock(side_effect=AssertionError("unsupported detail reached the clock"))
        diagnostics = BufferedDiagnostics("run", clock=clock)
        for field, value in (("reason", "raw-sdk-private-error"),
                             ("outcome", PrivateMetadata()), ("measurements", PrivateMetadata())):
            detail = LifecycleDetail("running")
            object.__setattr__(detail, field, value)

            diagnostics.emit(detail)

        self.assertEqual((diagnostics.drain_records(), diagnostics.dropped), ((), 3))
        clock.assert_not_called()

    def test_drops_measurements_when_values_are_unbounded_or_not_allowlisted(self) -> None:
        """Given invalid measurements; When emitted; Then drop rather than coerce or dump values."""
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1)
        for field, value in (("duration_ms", 2**63), ("item_count", -1), ("byte_count", True),
                             ("content_kind", "private-plugin-type"), ("changed", "private-flag")):
            measurements = DiagnosticMeasurements()
            object.__setattr__(measurements, field, value)

            diagnostics.emit(LifecycleDetail("running", measurements=measurements))

        self.assertEqual((diagnostics.drain_records(), diagnostics.dropped), ((), 5))

    def test_preserves_identifier_when_exact_safe_value_fits_the_bound(self) -> None:
        """Given a 64-character safe ID; When bounded; Then return the exact original string."""
        identity = "Ab_-" * 16

        result = diagnostic_values.bounded_identifier(identity)

        self.assertIs(result, identity)

    def test_omits_identifier_when_value_is_oversized_or_unsupported(self) -> None:
        """Given oversized/unsafe/blank IDs; When bounded; Then omit without truncation/coercion."""
        identities = ("x" * 65, "unsafe/path", "", " ", "\u79d8", PrivateIdentifier("safe"))

        for index, identity in enumerate(identities):
            with self.subTest(case=index):
                result = diagnostic_values.bounded_identifier(identity)

                self.assertIsNone(result)

    def test_emits_without_long_ids_when_configured_ids_exceed_diagnostic_bounds(self) -> None:
        """Given valid long config IDs; When helper-bound correlation is emitted; Then omit IDs."""
        identity = "x" * 65
        source = SourceConfig(id=identity, plugin="http_json")
        route = RouteConfig(id=identity, source_ids=(source.id,), target_ids=(identity,))
        target = TargetConfig(
            id=identity, client_id="client", destination={"url_env": "TARGET_URL"},
        )
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1)

        diagnostics.emit(RoutingDetail("route"), correlation=DiagnosticCorrelation(
            source_id=diagnostic_values.bounded_identifier(source.id),
            route_id=diagnostic_values.bounded_identifier(route.id),
            target_id=diagnostic_values.bounded_identifier(target.id),
            processor_id=diagnostic_values.bounded_identifier("unsafe/path"),
            event_id="event",
        ))
        records = diagnostics.drain_records()

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].correlation, DiagnosticCorrelation(event_id="event"))
        self.assertEqual(diagnostics.dropped, 0)
