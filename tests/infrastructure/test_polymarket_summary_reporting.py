import json
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.polymarket_shortening_errors import SummaryShorteningDetail
from relay_engine.infrastructure.json_log_format import LogLevel
from relay_engine.infrastructure.json_logging import open_json_logger
from tests.infrastructure.test_json_logging import common, parsed


@dataclass(frozen=True, slots=True, kw_only=True)
class PrivateDetail(SummaryShorteningDetail):
    prompt: str = "private-title-prompt-canary"
    reply: str = "private-reply-canary"
    url: str = "https://private.invalid/authorization-canary"
    error: BaseException = ValueError("private-error-canary")

    def __str__(self) -> str:
        raise AssertionError("detail formatting is forbidden")


class SummaryReportingJsonTests(IsolatedAsyncioTestCase):
    async def test_writes_safe_error_when_default_or_file_sink_is_selected(self) -> None:
        """Given private detail; When the owned sink publishes; Then emit one bounded safe ERROR."""
        levels: tuple[LogLevel, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
        detail = PrivateDetail(
            stage="call", failure_code="llm_error", duration_ms=8123,
            parent_count=10, child_count=30, input_bytes=32768,
            code="rate_limited", status_code=429, attempts=2, retryable=True,
            stop_reason="retry_after_exceeds_budget", last_error_code="rate_limited",
            retry_after_seconds=12.5,
        )
        report = PollingReport("top10", "summary_shortening_fallback", detail=detail)
        expected = common("polling", "ERROR") | {
            "source_id": "top10", "code": "summary_shortening_fallback",
            "error_code": "llm_error", "duration_ms": 8123, "fallback": True,
            "detail": {
                "stage": "call", "failure_code": "llm_error", "field": None,
                "parent_slot": None, "child_slot": None, "duration_ms": 8123,
                "parent_count": 10, "child_count": 30, "input_bytes": 32768,
                "reply_bytes": None, "json_line": None, "json_column": None,
                "code": "rate_limited", "status_code": 429, "attempts": 2,
                "retryable": True, "stop_reason": "retry_after_exceeds_budget",
                "last_error_code": "rate_limited", "retry_after_seconds": 12.5,
            },
        }
        with TemporaryDirectory() as directory:
            for level in levels:
                for file_sink in (False, True):
                    stderr = StringIO()
                    path = Path(directory) / f"{level}.jsonl"
                    with self.subTest(level=level, file_sink=file_sink):
                        # When
                        with patch("sys.stderr", stderr):
                            async with open_json_logger(
                                level, log_file=str(path) if file_sink else None,
                            ) as writer:
                                await writer.publish((report,), timestamp_ms=1234)
                        content = path.read_text() if file_sink else stderr.getvalue()
                        # Then
                        records = [json.loads(line) for line in content.splitlines()]
                        self.assertEqual(records, [] if level == "CRITICAL" else [expected])
                        self.assertLessEqual(len(content.encode()), 2048)
                        if file_sink:
                            self.assertEqual(stderr.getvalue(), "")

    async def test_keeps_syntax_location_when_decoder_reports_first_issue(self) -> None:
        """Given safe syntax coordinates; When publishing; Then preserve scalars only."""
        stream = StringIO()
        telemetry = InMemoryTelemetry(("top10",), clock=lambda: 99)
        telemetry.emit(PollingReport("top10", "summary_shortening_fallback", detail=PrivateDetail(
            stage="json", failure_code="invalid_json", field="document", duration_ms=7,
            parent_slot=10, child_slot=3, reply_bytes=65536, json_line=12, json_column=8,
        )))

        # When
        async with open_json_logger("DEBUG", stream=stream) as writer:
            await writer.publish(telemetry.drain_records(), timestamp_ms=1234)

        # Then
        record, = parsed(stream)
        detail = record["detail"]
        assert isinstance(detail, dict)
        self.assertEqual((detail["field"], detail["parent_slot"], detail["child_slot"],
                          detail["json_line"], detail["json_column"], detail["reply_bytes"]),
                         ("document", 10, 3, 12, 8, 65536))
        self.assertTrue(all(detail[key] is None for key in (
            "code", "status_code", "attempts", "retryable", "stop_reason",
            "last_error_code", "retry_after_seconds",
        )))
        self.assertNotIn("private-", stream.getvalue())
        self.assertNotIn("Traceback", stream.getvalue())

    async def test_counts_sink_failure_when_fallback_cannot_be_written(self) -> None:
        """Given a known sink error; When publishing fallback; Then account without raising."""
        class BrokenStream(StringIO):
            def write(self, value: str) -> int:
                raise OSError("private-write-error-canary")

        report = PollingReport(
            "top10", "summary_shortening_fallback", detail=SummaryShorteningDetail(
                stage="input", failure_code="input_limit", input_bytes=32769,
            ),
        )

        # When
        async with open_json_logger("INFO", stream=BrokenStream()) as writer:
            await writer.publish((report,), timestamp_ms=1234)

        # Then
        self.assertEqual(writer.failures, 1)
