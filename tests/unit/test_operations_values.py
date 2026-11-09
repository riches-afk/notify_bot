from dataclasses import FrozenInstanceError, fields, replace
from unittest import TestCase

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.operations import (
    DatabaseSample,
    DeliveryStatus,
    EventStatus,
    QueueItem,
    StatusReport,
    StorageFootprint,
)


def database_sample() -> DatabaseSample:
    return DatabaseSample(
        as_of_ms=100, pending_events=2, routed_events=3, dead_events=1,
        pending_deliveries=4, sending_deliveries=1, retry_deliveries=2,
        succeeded_deliveries=8, dead_deliveries=1, open_routing_dlq=1,
        open_delivery_dlq=1, oldest_pending_at_ms=10,
        footprint=StorageFootprint(101, 4096, 8192, 1_000_000),
    )


class OperationsValueTests(TestCase):
    def test_preserves_disk_provenance_when_database_gauges_are_sampled(self) -> None:
        """Given independent DB/filesystem samples; When composing status; Then keep both times."""
        sample = database_sample()

        report = StatusReport(database=sample, runtime=None, healthy=False)

        self.assertEqual(report.database.as_of_ms, 100)
        self.assertEqual(report.database.footprint.sampled_at_ms, 101)
        self.assertEqual(report.database.footprint.provenance, "filesystem")
        self.assertEqual(
            (sample.footprint.database_bytes, sample.footprint.wal_bytes,
             sample.footprint.free_bytes), (4096, 8192, 1_000_000),
        )
        self.assertIsNone(report.runtime)

    def test_accepts_empty_database_when_no_pending_work_exists(self) -> None:
        """Given zero gauges; When composing a cold sample; Then keep absent oldest pending."""
        footprint = StorageFootprint(0, 0, 0, 0)

        empty = DatabaseSample(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, None, footprint)

        self.assertIsNone(empty.oldest_pending_at_ms)
        self.assertEqual(empty.pending_events + empty.pending_deliveries, 0)

    def test_rejects_sample_when_counts_or_timestamps_are_negative(self) -> None:
        """Given negative counters/times; When composing a DB sample; Then reject each field."""
        sample = database_sample()

        for item in fields(sample):
            if item.name != "footprint":
                with self.subTest(field=item.name):
                    self.assertRaises(ValueConstraintError, replace, sample, **{item.name: -1})

    def test_rejects_footprint_when_measurements_are_not_nonnegative_integers(self) -> None:
        """Given invalid filesystem measurements; When composing; Then reject unsafe numbers."""
        footprint = database_sample().footprint

        for name in ("sampled_at_ms", "database_bytes", "wal_bytes", "free_bytes"):
            for invalid in (-1, True, 1.5):
                with self.subTest(field=name, value=invalid):
                    self.assertRaises(ValueConstraintError, replace, footprint, **{name: invalid})

    def test_keeps_queue_work_when_status_is_admissible_for_its_kind(self) -> None:
        """Given pending routing and active deliveries; When building views; Then retain work."""
        statuses: tuple[DeliveryStatus, ...] = ("pending", "sending", "retry")

        routing = QueueItem("routing", "event", "event", "pending", 0, 0)
        deliveries = tuple(QueueItem("delivery", "send", "event", status, 10, 2)
                           for status in statuses)

        self.assertEqual(routing.status, "pending")
        self.assertEqual(tuple(item.status for item in deliveries), statuses)

    def test_rejects_queue_when_kind_and_status_are_incompatible(self) -> None:
        """Given terminal/cross-kind states; When building queue views; Then exclude non-work."""
        statuses: tuple[EventStatus | DeliveryStatus, ...] = (
            "pending", "routed", "dead", "sending", "retry", "succeeded",
        )

        for status in statuses:
            if status != "pending":
                with self.subTest(kind="routing", status=status):
                    self.assertRaises(ValueConstraintError, QueueItem,
                                      "routing", "event", "event", status, 0, 0)
            if status in ("routed", "dead", "succeeded"):
                with self.subTest(kind="delivery", status=status):
                    self.assertRaises(ValueConstraintError, QueueItem,
                                      "delivery", "send", "event", status, 0, 0)

    def test_rejects_queue_when_identity_time_or_attempts_are_invalid(self) -> None:
        """Given unusable metadata; When composing a queue item; Then reject before rendering."""
        item = QueueItem("delivery", "send", "event", "retry", 0, 0)

        for name, invalid in (("id", " "), ("event_id", ""),
                              ("next_attempt_at_ms", -1), ("attempts", -1)):
            with self.subTest(field=name):
                self.assertRaises(ValueConstraintError, replace, item, **{name: invalid})

    def test_rejects_unknown_metadata_when_queue_json_crosses_the_boundary(self) -> None:
        """Given accidental payload metadata; When decoding queue JSON; Then fail closed."""
        raw = ('{"kind":"routing","id":"event","event_id":"event",'
               '"status":"pending","next_attempt_at_ms":0,"attempts":0,"payload":"private"}')

        with self.assertRaises(ValidationError):
            TypeAdapter(QueueItem).validate_json(raw, strict=True)

    def test_rejects_assignment_when_operational_values_are_owned(self) -> None:
        """Given shared operational values; When assigning; Then retain frozen slotted state."""
        sample = database_sample()
        values = (sample.footprint, sample, StatusReport(sample, None, False),
                  QueueItem("routing", "event", "event", "pending", 0, 0))

        for value in values:
            with self.subTest(value=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, fields(value)[0].name, None)
            self.assertFalse(hasattr(value, "__dict__"))
