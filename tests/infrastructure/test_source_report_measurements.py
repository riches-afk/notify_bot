from io import StringIO
from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.streaming import StreamReport
from relay_engine.infrastructure.json_logging import open_json_logger
from tests.infrastructure.test_json_logging import common, parsed


class SourceReportMeasurementTests(IsolatedAsyncioTestCase):
    async def test_includes_backlog_when_polling_report_has_measurement(self) -> None:
        """Given pressure/resume facts; When published at INFO; Then preserve backlog and levels."""
        stream = StringIO()

        async with open_json_logger("INFO", stream=stream) as writer:
            await writer.publish((PollingReport("feed", "backlog_soft", backlog=10),
                                  PollingReport("feed", "backlog_resumed", backlog=0)),
                                 timestamp_ms=1234)

        self.assertEqual(parsed(stream), [
            common("polling", "WARNING") | {"source_id": "feed", "code": "backlog_soft",
                                            "backlog": 10},
            common("polling") | {"source_id": "feed", "code": "backlog_resumed", "backlog": 0},
        ])

    async def test_includes_delay_and_backlog_when_stream_reports_have_measurements(self) -> None:
        """Given retry/pressure facts; When published at INFO; Then include optional values."""
        stream = StringIO()

        async with open_json_logger("INFO", stream=stream) as writer:
            await writer.publish((StreamReport("feed", "backlog_hard", backlog=20),
                                  StreamReport("feed", "reconnect_scheduled", delay_seconds=1.25),
                                  StreamReport("feed", "backlog_resumed", backlog=0)),
                                 timestamp_ms=1234)

        self.assertEqual(parsed(stream), [
            common("streaming", "WARNING") | {"source_id": "feed", "code": "backlog_hard",
                                              "backlog": 20},
            common("streaming", "WARNING") | {"source_id": "feed", "code": "reconnect_scheduled",
                                              "delay_seconds": 1.25},
            common("streaming") | {"source_id": "feed", "code": "backlog_resumed", "backlog": 0},
        ])

    async def test_keeps_legacy_shape_when_source_measurements_are_absent(self) -> None:
        """Given reports without measurements; When published; Then add no null measurement keys."""
        stream = StringIO()

        async with open_json_logger("INFO", stream=stream) as writer:
            await writer.publish((PollingReport("feed", "poll_ok"),
                                  StreamReport("feed", "stream_ok")), timestamp_ms=1234)

        self.assertEqual(parsed(stream), [
            common("polling") | {"source_id": "feed", "code": "poll_ok"},
            common("streaming") | {"source_id": "feed", "code": "stream_ok"},
        ])
