from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests.manual.logging_checks import (
    DebugRecord,
    LogBundle,
    ReportRecord,
    file_records,
    private_output,
    verify_failure,
)


def failure_bundle() -> LogBundle:
    send = DebugRecord(
        timestamp_utc="1970-01-01T00:00:00.000Z", timestamp_ms=0,
        level="DEBUG", component="delivery", run_id="run", source_id=None,
        event_id="event", route_id="route", target_id="second", delivery_id="one",
        processor_id=None, attempt_no=1, stage="send", outcome="unknown", reason="destination",
        duration_ms=17, item_count=None, byte_count=None, content_kind="text", changed=None,
    )
    sends = (send, send.model_copy(update={"delivery_id": "two"}))
    acknowledgements = tuple(item.model_copy(update={
        "stage": "settle", "outcome": "succeeded", "changed": True,
    }) for item in sends)
    reports = tuple(ReportRecord(
        level="WARNING", component="repository", operation="finish_failure",
        error_code="send_unknown", affected=1, delivery_id=item.delivery_id,
    ) for item in sends)
    return LogBundle(b"", (*sends, *acknowledgements), reports)


class LoggingAcceptanceCheckTests(TestCase):
    def test_skips_previous_lifecycle_when_current_run_has_no_complete_record(self) -> None:
        """Given old running JSON and a partial tail; When reading this run; Then return nothing."""
        previous = b'{"level":"INFO","component":"runtime","phase":"running"}\n'
        partial = b'{"level":"INFO","component":"runtime","phase":"running"}'
        with TemporaryDirectory() as directory:
            path = Path(directory) / "relay.jsonl"
            path.write_bytes(previous + partial)

            records = tuple(file_records(path, len(previous)))

        self.assertEqual(records, ())

    def test_reads_current_records_when_file_has_prefix_and_partial_tail(self) -> None:
        """Given prior logs and a partial tail; When reading this run; Then return complete JSON."""
        previous = b'{"level":"INFO","component":"runtime","phase":"running"}\n'
        current = b'{"level":"INFO","component":"runtime","phase":"starting"}\n'
        with TemporaryDirectory() as directory:
            path = Path(directory) / "relay.jsonl"
            path.write_bytes(previous + current + b'{"level":')

            records = tuple(file_records(path, len(previous)))

        self.assertEqual(records, ({"level": "INFO", "component": "runtime", "phase": "starting"},))

    def test_waits_for_file_when_logger_has_not_opened_it_yet(self) -> None:
        """Given a daemon before setup; When reading its absent file; Then keep waiting."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "relay.jsonl"

            records = tuple(file_records(path, 0))

        self.assertEqual(records, ())

    def test_accepts_ack_when_unknown_send_has_correlated_failure_reports(self) -> None:
        """Given uncertain sends with ACKs; When audited; Then return only acknowledged IDs."""
        bundle = failure_bundle()

        identities = verify_failure(bundle)

        self.assertEqual(identities, {"one", "two"})

    def test_rejects_ack_when_one_delivery_ack_is_missing(self) -> None:
        """Given one missing failure ACK; When audited; Then a send result cannot stand in."""
        bundle = failure_bundle()
        missing = LogBundle(bundle.raw, bundle.debug[:-1], bundle.reports)

        with self.assertRaises(AssertionError):
            verify_failure(missing)

    def test_rejects_ack_when_one_ack_is_duplicated_for_two_deliveries(self) -> None:
        """Given equal ACK counts but wrong identity; When audited; Then require both IDs."""
        bundle = failure_bundle()
        duplicated = LogBundle(bundle.raw, (*bundle.debug[:-1], bundle.debug[-2]), bundle.reports)

        with self.assertRaises(AssertionError):
            verify_failure(duplicated)

    def test_rejects_success_when_unknown_send_is_reported_successful(self) -> None:
        """Given a false success for an uncertain send; When audited; Then reject the claim."""
        bundle = failure_bundle()
        false_success = LogBundle(bundle.raw, tuple(item.model_copy(update={
            "outcome": "succeeded",
        }) if item.stage == "send" else item for item in bundle.debug), bundle.reports)

        with self.assertRaises(AssertionError):
            verify_failure(false_success)

    def test_rejects_safe_failure_when_expected_code_is_replaced_by_http_status(self) -> None:
        """Given invented SDK status detail; When audited; Then require the actual safe code."""
        bundle = failure_bundle()
        invented = LogBundle(bundle.raw, bundle.debug, tuple(item.model_copy(update={
            "error_code": "http_500",
        }) for item in bundle.reports))

        with self.assertRaises(AssertionError):
            verify_failure(invented)

    def test_rejects_retention_when_any_private_canary_is_in_output(self) -> None:
        """Given private fixture bytes; When checking retention; Then fail before writing them."""
        canaries = ("header-private", "body-private", "destination-private", "cursor-private")

        for canary in canaries:
            with self.subTest(kind=canary.split("-")[0]), self.assertRaises(AssertionError):
                private_output(f'{{"unexpected":"{canary}"}}'.encode(), canaries)
