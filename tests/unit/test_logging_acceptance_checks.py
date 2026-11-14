from unittest import TestCase

from tests.manual.logging_checks import (
    DebugRecord,
    LogBundle,
    ReportRecord,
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
