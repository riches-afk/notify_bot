from unittest import TestCase
from unittest.mock import patch

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.contracts.observability import RuntimeTelemetry
from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.delivery_errors import DELIVERY_ERROR_SUMMARIES
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import OperationCount, RepositoryOutcome, SourceStatus


class TelemetryTests(TestCase):
    def test_samples_only_acknowledged_operations_when_counts_are_zero_or_multiple(self) -> None:
        """Given mixed acks; When sampled; Then count calls separately from affected records."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 91)
        telemetry.emit(RepositoryOutcome("commit_batch", 2, source_id="feed", offered=3))
        telemetry.emit(RepositoryOutcome("commit_batch", 0, source_id="feed", offered=3))
        telemetry.emit(RepositoryOutcome("commit_batch", 0, source_id="feed", offered=0))
        telemetry.emit(RepositoryOutcome("recover_expired_claims", 4))
        telemetry.emit(RepositoryOutcome("recover_expired_claims", 0))

        port: RuntimeTelemetry = telemetry
        sample = port.sample(123)

        self.assertEqual(sample.as_of_ms, 123)
        self.assertIn(OperationCount("commit_batch", 3, 2), sample.operations)
        self.assertIn(OperationCount("recover_expired_claims", 2, 4), sample.operations)
        self.assertEqual(len(sample.operations), 8)
        self.assertEqual(sample.sources, (SourceStatus("feed", None),))
        metrics = dict(telemetry.metric_counts())
        self.assertEqual(metrics["inbound_inserted_total"], 2)
        self.assertEqual(metrics["inbound_duplicate_total"], 4)

    def test_marks_success_at_report_time_when_progress_is_valid(self) -> None:
        """Given no progress yet; When success reports arrive; Then use the injected ack clock."""
        now = 11
        telemetry = InMemoryTelemetry(("feed", "live"), clock=lambda: now)
        telemetry.emit(StreamReport("live", "reconnect_scheduled", delay_seconds=1))
        telemetry.emit(RepositoryOutcome("commit_batch", 0, source_id="feed", offered=0))
        self.assertEqual(telemetry.sample(20).sources,
                         (SourceStatus("feed", None), SourceStatus("live", None)))

        telemetry.emit(PollingReport("feed", "poll_ok"))
        now = 37
        telemetry.emit(StreamReport("live", "stream_ok"))

        self.assertEqual(telemetry.sample(50).sources,
                         (SourceStatus("feed", 11), SourceStatus("live", 37)))

    def test_keeps_success_unchanged_when_failures_pressure_or_global_reports_arrive(self) -> None:
        """Given a prior ack; When non-success reports arrive; Then retain its timestamp."""
        now = 10
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: now)
        telemetry.emit(PollingReport("feed", "poll_ok"))
        now = 99

        telemetry.emit(PollingReport("feed", "poll_failed", "request"))
        telemetry.emit(PollingReport("feed", "fetch_timeout"))
        telemetry.emit(PollingReport("feed", "backlog_hard", backlog=100))
        telemetry.emit(StreamReport("feed", "gap_risk", "disconnect"))
        telemetry.emit(PollingReport(None, "scheduler_failed"))

        self.assertEqual(telemetry.sample(100).sources, (SourceStatus("feed", 10),))
        metrics = dict(telemetry.metric_counts())
        self.assertEqual(metrics["source_fetch_errors_total"], 2)
        self.assertEqual(metrics["source_fetch_success_total"], 1)
        self.assertEqual(metrics["ws_gap_risk_total"], 1)

    def test_rejects_unknown_sources_without_mutation_when_inventory_is_fixed(self) -> None:
        """Given fixed labels; When unknown reports arrive; Then reject before mutation."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        before = telemetry.metric_counts()
        reports = (PollingReport("unknown", "poll_ok"), StreamReport("unknown", "stream_ok"),
                   RepositoryOutcome("commit_batch", 1, source_id="unknown", offered=1))

        for report in reports:
            with self.subTest(report=report), self.assertRaises(ValueConstraintError):
                telemetry.emit(report)

        self.assertEqual(telemetry.metric_counts(), before)
        self.assertEqual(telemetry.drain_records(), ())
        self.assertEqual(telemetry.sample(2).sources, (SourceStatus("feed", None),))

    def test_rejects_invalid_inventory_when_sources_are_unsafe_or_repeated(self) -> None:
        """Given invalid configured IDs; When constructing; Then refuse ambiguous metric labels."""
        for sources in (("feed", "feed"), ("https://secret",), ("",)):
            with self.subTest(sources=sources), self.assertRaises(ValueConstraintError):
                InMemoryTelemetry(sources, clock=lambda: 1)

    def test_resets_process_local_observations_when_a_new_runtime_is_constructed(self) -> None:
        """Given prior in-memory success; When restarting; Then do not invent hydrated success."""
        previous = InMemoryTelemetry(("feed",), clock=lambda: 90)
        previous.emit(PollingReport("feed", "poll_ok"))
        previous.emit(RepositoryOutcome("finish_success", 1))

        restarted = InMemoryTelemetry(("feed",), clock=lambda: 100)

        self.assertEqual(restarted.sample(100).sources, (SourceStatus("feed", None),))
        self.assertTrue(all(count.calls == count.affected == 0
                            for count in restarted.sample(100).operations))
        self.assertTrue(all(value == 0 for _, value in restarted.metric_counts()))
        self.assertEqual(restarted.drain_records(), ())

    def test_drops_only_old_observability_records_when_the_buffer_is_full(self) -> None:
        """Given 1027 correlated acks; When draining; Then retain 1024 and report three drops."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        keys = tuple(key for key, _ in telemetry.metric_counts())

        for index in range(1027):
            telemetry.emit(RepositoryOutcome("finish_success", 1, event_id=f"event_{index}"))
        records = telemetry.drain_records()

        self.assertEqual(len(records), 1024)
        self.assertEqual(records[0], RepositoryOutcome("finish_success", 1, event_id="event_3"))
        self.assertEqual(records[-1], RepositoryOutcome("finish_success", 1, event_id="event_1026"))
        self.assertEqual(telemetry.drain_records(), ())
        self.assertEqual(tuple(key for key, _ in telemetry.metric_counts()), keys)
        self.assertEqual(
            dict(telemetry.metric_counts())["observation_records_dropped_total"], 3,
        )
        self.assertIn(OperationCount("finish_success", 1027, 1027), telemetry.sample(2).operations)

    def test_uses_no_io_logging_or_tasks_when_emitting_safe_records(self) -> None:
        """Given safe report values; When emitted outside a loop; Then only mutate local memory."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 10)
        records = (PollingReport("feed", "poll_failed", "decode"),
                   StreamReport("feed", "gap_risk", "shutdown"),
                   RepositoryOutcome("finish_failure", 1, event_id="event", route_id="route",
                                     target_id="target", delivery_id="delivery", attempt_no=9,
                                     error_code="send_unknown"))

        with (patch("builtins.open", side_effect=AssertionError("I/O")),
              patch("socket.socket", side_effect=AssertionError("network")),
              patch("logging.Logger._log", side_effect=AssertionError("logging")),
              patch("asyncio.create_task", side_effect=AssertionError("task"))):
            for record in records:
                telemetry.emit(record)

        self.assertEqual(telemetry.drain_records(), records)
        self.assertTrue(all(key.isidentifier() and key.islower()
                            for key, _ in telemetry.metric_counts()))

    def test_counts_only_explicit_unknown_codes_when_all_delivery_errors_are_observed(self) -> None:
        """Given all delivery codes and a generic failure; When counted; Then match two codes."""
        telemetry = InMemoryTelemetry(("feed",), clock=lambda: 1)
        for code in DELIVERY_ERROR_SUMMARIES:
            telemetry.emit(RepositoryOutcome("finish_failure", 1, error_code=code))
        telemetry.emit(RepositoryOutcome("finish_failure", 1))

        metrics = dict(telemetry.metric_counts())

        self.assertEqual(metrics["delivery_unknown_total"], 2)
        self.assertEqual(metrics["repository_finish_failure_calls_total"],
                         len(DELIVERY_ERROR_SUMMARIES) + 1)
