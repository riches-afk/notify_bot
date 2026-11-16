from io import StringIO
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.runtime_status import RepositoryOutcome
from relay_engine.infrastructure.json_logging import open_json_logger
from tests.infrastructure.test_json_logging import common, parsed


class TelemetryJsonIntegrationTests(IsolatedAsyncioTestCase):
    async def test_publishes_plain_aggregate_counts_when_real_telemetry_is_supplied(self) -> None:
        """Given observed reports and acks; When published directly; Then emit fixed JSON counts."""
        telemetry = InMemoryTelemetry(("feed", "live"), clock=lambda: 77)
        records: tuple[PollingReport | StreamReport | RepositoryOutcome, ...] = (
            RepositoryOutcome("commit_batch", 2, source_id="feed", offered=3),
            RepositoryOutcome("commit_batch", 0, source_id="live", offered=2),
            RepositoryOutcome("commit_batch", 0, source_id="feed", offered=0),
            RepositoryOutcome("complete_routing", 1, event_id="event_one"),
            RepositoryOutcome("complete_routing", 1, event_id="event_two"),
            RepositoryOutcome("fail_routing", 1, error_code="processor_failed"),
            RepositoryOutcome("finish_success", 1, event_id="event_one", route_id="route",
                              target_id="target", delivery_id="delivery", attempt_no=3),
            RepositoryOutcome("finish_failure", 1, error_code="send_unknown"),
            RepositoryOutcome("finish_failure", 1, error_code="send_timeout"),
            RepositoryOutcome("finish_failure", 1, error_code="send_transient"),
            RepositoryOutcome("finish_failure", 1, error_code="send_cancelled"),
            RepositoryOutcome("finish_failure", 1),
            RepositoryOutcome("reject_delivery", 1, error_code="destination_invalid"),
            RepositoryOutcome("release_unstarted", 1, error_code="send_not_started"),
            RepositoryOutcome("recover_expired_claims", 3),
            RepositoryOutcome("recover_expired_claims", 0),
            PollingReport("feed", "poll_ok"),
            StreamReport("live", "stream_ok"),
            StreamReport("live", "stream_ok"),
            PollingReport("feed", "poll_failed", "request"),
            PollingReport("feed", "fetch_timeout"),
            StreamReport("live", "stream_failed", "decode"),
            StreamReport("live", "stream_ended"),
            StreamReport("live", "reconnect_scheduled"),
            StreamReport("live", "reconnect_scheduled"),
            StreamReport("live", "gap_risk", "disconnect"),
            PollingReport(None, "scheduler_failed"),
            StreamReport("live", "frame_rejected", "mapping"),
            PollingReport("feed", "backlog_hard", backlog=100),
        )
        for record in records:
            telemetry.emit(record)
        stream = StringIO()

        async with open_json_logger("INFO", stream=stream) as writer:
            await writer.publish(telemetry.drain_records(), timestamp_ms=1234,
                                 metrics=telemetry.metric_counts())

        self.assertEqual(parsed(stream)[-1], common("metrics") | {"counts": {
            "repository_commit_batch_calls_total": 3,
            "repository_commit_batch_affected_total": 2,
            "repository_complete_routing_calls_total": 2,
            "repository_complete_routing_affected_total": 2,
            "repository_fail_routing_calls_total": 1,
            "repository_fail_routing_affected_total": 1,
            "repository_finish_success_calls_total": 1,
            "repository_finish_success_affected_total": 1,
            "repository_finish_failure_calls_total": 5,
            "repository_finish_failure_affected_total": 5,
            "repository_reject_delivery_calls_total": 1,
            "repository_reject_delivery_affected_total": 1,
            "repository_release_unstarted_calls_total": 1,
            "repository_release_unstarted_affected_total": 1,
            "repository_recover_expired_claims_calls_total": 2,
            "repository_recover_expired_claims_affected_total": 3,
            "source_fetch_success_total": 3,
            "source_fetch_errors_total": 4,
            "ws_reconnect_total": 2,
            "ws_gap_risk_total": 1,
            "inbound_inserted_total": 2,
            "inbound_duplicate_total": 3,
            "route_success_total": 2,
            "route_error_total": 1,
            "delivery_success_total": 1,
            "delivery_unknown_total": 2,
            "observation_records_dropped_total": 0,
        }})
        self.assertEqual(parsed(stream)[6]["delivery_id"], "delivery")
        self.assertEqual([
            record for record in parsed(stream)
            if record.get("operation") == "recover_expired_claims"
        ], [common("repository", "WARNING") | {
            "operation": "recover_expired_claims", "affected": 3,
            "offered": None, "duplicates": None,
        }])

    async def test_publishes_drop_counts_when_source_and_event_inventories_are_large(self) -> None:
        """Given many IDs and overflowing records; When published; Then keep metrics bounded."""
        telemetry = InMemoryTelemetry(tuple(f"source_{index}" for index in range(200)),
                                      clock=lambda: 1)
        for index in range(1027):
            telemetry.emit(RepositoryOutcome("finish_success", 1, event_id=f"event_{index}"))
        stream = StringIO()

        async with open_json_logger("INFO", stream=stream) as writer:
            await writer.publish(telemetry.drain_records(), timestamp_ms=1234,
                                 metrics=telemetry.metric_counts())

        published = parsed(stream)
        self.assertEqual(len(published), 1025)
        self.assertEqual(published[0]["event_id"], "event_3")
        counts = published[-1]["counts"]
        assert isinstance(counts, dict)
        self.assertEqual(len(counts), 27)
        self.assertEqual(counts["observation_records_dropped_total"], 3)
        self.assertEqual(counts["delivery_success_total"], 1027)
        self.assertTrue(all(name.isidentifier() and name.islower() for name in counts))
