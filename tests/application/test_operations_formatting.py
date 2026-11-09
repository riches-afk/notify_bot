import json
from dataclasses import replace
from unittest import TestCase

from pydantic import TypeAdapter

from relay_engine.application.operations_formatting import format_queue, format_status
from relay_engine.domain.operations import QueueItem, StatusReport
from relay_engine.domain.runtime_status import OperationCount, SourceStatus, TelemetrySample
from tests.unit.test_operations_values import database_sample
from tests.unit.test_runtime_status_values import runtime_snapshot


class OperationsFormattingTests(TestCase):
    def test_preserves_durable_metadata_when_runtime_observations_are_absent(self) -> None:
        """Given durable gauges; When formatting status; Then retain safe fields and provenance."""
        report = StatusReport(database_sample(), None, False)

        output = format_status(report)

        self.assertEqual(json.loads(output), {
            "database": {
                "as_of_ms": 100, "pending_events": 2, "routed_events": 3, "dead_events": 1,
                "pending_deliveries": 4, "sending_deliveries": 1, "retry_deliveries": 2,
                "succeeded_deliveries": 8, "dead_deliveries": 1, "open_routing_dlq": 1,
                "open_delivery_dlq": 1, "oldest_pending_at_ms": 10,
                "footprint": {
                    "sampled_at_ms": 101, "database_bytes": 4096, "wal_bytes": 8192,
                    "free_bytes": 1_000_000, "provenance": "filesystem",
                },
            },
            "runtime": None, "healthy": False,
        })

    def test_preserves_runtime_metadata_when_sources_have_mixed_observation_times(self) -> None:
        """Given runtime identity/counters/sources; When formatting; Then retain strict values."""
        runtime = replace(runtime_snapshot(), telemetry=TelemetrySample(
            202, (OperationCount("commit_batch", 3, 8), OperationCount("finish_success", 5, 4)),
            (SourceStatus("feed", 200), SourceStatus("stream", None)),
        ))
        report = StatusReport(database_sample(), runtime, True)

        output = format_status(report)

        self.assertEqual(TypeAdapter(StatusReport).validate_json(output, strict=True), report)

    def test_retains_null_oldest_time_when_database_has_no_pending_observation(self) -> None:
        """Given an absent oldest time; When formatting status; Then encode null, not omission."""
        report = StatusReport(replace(database_sample(), oldest_pending_at_ms=None), None, False)

        output = format_status(report)

        self.assertEqual(TypeAdapter(StatusReport).validate_json(output, strict=True), report)

    def test_preserves_order_and_metadata_when_queue_mixes_routing_and_delivery(self) -> None:
        """Given mixed queue work; When formatting; Then retain identity/status/counter values."""
        items = (
            QueueItem("routing", "event-\u6d88\u606f", "event-\u6d88\u606f", "pending", 0, 0),
            QueueItem("delivery", "first", "event-\u6d88\u606f", "retry", 9_000_000_000_000, 3),
            QueueItem("delivery", "second", "other", "sending", 123, 1),
        )

        output = format_queue(items)

        self.assertEqual(
            TypeAdapter(tuple[QueueItem, ...]).validate_json(output, strict=True), items,
        )

    def test_formats_empty_array_when_queue_has_no_work(self) -> None:
        """Given no queued work; When formatting; Then produce a JSON array with no entries."""
        items: tuple[QueueItem, ...] = ()

        output = format_queue(items)

        self.assertEqual(json.loads(output), [])
