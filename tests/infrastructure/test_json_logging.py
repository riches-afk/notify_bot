import json
import logging
from dataclasses import dataclass
from io import StringIO
from typing import Literal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.contracts.polling import PollingReport
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.runtime_status import RepositoryOperation, RepositoryOutcome, RuntimePhase
from relay_engine.infrastructure.json_logging import open_json_logger


@dataclass(frozen=True, slots=True, weakref_slot=True)
class PrivateOutcome(RepositoryOutcome):
    _private: str = "https://private.invalid/authorization-payload"
    _error: BaseException | None = None

    def __str__(self) -> str:
        raise AssertionError("report formatting is forbidden")


@dataclass(frozen=True, slots=True)
class PrivatePollingReport(PollingReport):
    _payload: str = "private-payload-authorization-canary"


@dataclass(frozen=True, slots=True)
class PrivateStreamReport(StreamReport):
    _error: BaseException | None = None


def parsed(stream: StringIO) -> list[dict[str, JsonValue]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def common(component: str, level: str = "INFO") -> dict[str, JsonValue]:
    return {
        "timestamp_utc": "1970-01-01T00:00:01.234Z", "level": level,
        "component": component, "source_id": None, "event_id": None,
        "route_id": None, "target_id": None, "delivery_id": None,
        "attempt_no": None, "error_code": None, "duration_ms": None,
    }


class JsonLoggingTests(IsolatedAsyncioTestCase):
    async def test_whitelists_fields_when_repository_outcomes_include_private_state(self) -> None:
        """Given two private outcomes; When published; Then expose only safe acknowledged facts."""
        stream = StringIO()
        outcomes = (
            PrivateOutcome("commit_batch", 2, source_id="feed", offered=5,
                           _error=RuntimeError("private-exception-canary")),
            PrivateOutcome("finish_failure", 1, event_id="event", source_id="feed",
                           route_id="route", target_id="target", delivery_id="delivery",
                           attempt_no=2, error_code="send_timeout"),
        )

        async with open_json_logger("DEBUG", stream=stream) as writer:
            await writer.publish(outcomes, timestamp_ms=1234)

        self.assertEqual(parsed(stream), [
            common("repository") | {"operation": "commit_batch", "affected": 2,
                                    "offered": 5, "duplicates": 3, "source_id": "feed"},
            common("repository", "WARNING") | {
                "operation": "finish_failure", "affected": 1, "offered": None,
                "duplicates": None, "event_id": "event", "source_id": "feed",
                "route_id": "route", "target_id": "target", "delivery_id": "delivery",
                "attempt_no": 2, "error_code": "send_timeout",
            },
        ])

    async def test_preserves_codes_when_safe_source_reports_are_published(self) -> None:
        """Given safe source reports; When published; Then retain codes without source internals."""
        stream = StringIO()

        async with open_json_logger("DEBUG", stream=stream) as writer:
            await writer.publish((
                PrivatePollingReport("http_feed", "poll_failed", "decode"),
                PrivateStreamReport("ws_feed", "gap_risk", "disconnect",
                                    _error=RuntimeError("private-source-exception-canary")),
            ), timestamp_ms=1234)

        self.assertEqual(parsed(stream), [
            common("polling", "WARNING") | {"source_id": "http_feed", "code": "poll_failed",
                                             "error_code": "decode"},
            common("streaming", "WARNING") | {"source_id": "ws_feed", "code": "gap_risk",
                                               "error_code": "disconnect"},
        ])

    async def test_filters_levels_when_threshold_is_configured(self) -> None:
        """Given each level; When publishing mixed severity; Then honor the threshold."""
        levels: tuple[Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], ...] = (
            "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL",
        )
        for level, expected in zip(levels, (5, 4, 3, 1, 0), strict=True):
            stream = StringIO()
            with self.subTest(level=level):
                async with open_json_logger(level, stream=stream) as writer:
                    await writer.publish((RepositoryOutcome("recover_expired_claims", 0),
                                          RepositoryOutcome("recover_expired_claims", 3),
                                          PollingReport("feed", "poll_ok"),
                                          StreamReport("feed", "reconnect_scheduled")),
                                         timestamp_ms=1234, phase="failed")
                self.assertEqual(len(parsed(stream)), expected)

    async def test_maps_all_variants_when_every_report_code_is_published(self) -> None:
        """Given every report variant; When published; Then distinguish progress from warnings."""
        polling_codes: tuple[PollingReport, ...] = (
            PollingReport("feed", "poll_ok"), PollingReport("feed", "backlog_resumed"),
            PollingReport("feed", "poll_failed"), PollingReport("feed", "fetch_timeout"),
            PollingReport("feed", "backlog_soft"), PollingReport("feed", "backlog_hard"),
            PollingReport(None, "scheduler_failed"),
        )
        stream_codes: tuple[StreamReport, ...] = (
            StreamReport("feed", "stream_ok"), StreamReport("feed", "backlog_resumed"),
            StreamReport("feed", "stream_failed"), StreamReport("feed", "stream_ended"),
            StreamReport("feed", "frame_rejected"), StreamReport("feed", "reconnect_scheduled"),
            StreamReport("feed", "backlog_soft"), StreamReport("feed", "backlog_hard"),
            StreamReport("feed", "gap_risk"),
        )
        operations: tuple[RepositoryOperation, ...] = (
            "commit_batch", "complete_routing", "finish_success", "fail_routing",
            "finish_failure", "reject_delivery", "release_unstarted", "recover_expired_claims",
        )
        stream = StringIO()

        async with open_json_logger("DEBUG", stream=stream) as writer:
            await writer.publish(polling_codes + stream_codes + tuple(
                RepositoryOutcome(operation, 0) for operation in operations
            ), timestamp_ms=1234)

        self.assertEqual([record["level"] for record in parsed(stream)],
                         ["INFO"] * 2 + ["WARNING"] * 5 + ["INFO"] * 2 + ["WARNING"] * 7
                          + ["INFO"] * 3 + ["WARNING"] * 4 + ["DEBUG"])

    async def test_emits_fixed_counts_when_metrics_and_lifecycle_are_supplied(self) -> None:
        """Given aggregate counters and phases; When published; Then use fixed unlabeled records."""
        stream = StringIO()
        phases: tuple[RuntimePhase, ...] = ("starting", "running", "stopping", "failed", "stopped")

        async with open_json_logger("INFO", stream=stream) as writer:
            await writer.publish((), timestamp_ms=1234,
                                 metrics=(("inbound_inserted_total", 7), ("ws_gap_risk_total", 2)))
            for phase in phases:
                await writer.publish((), timestamp_ms=1234, phase=phase)

        expected = [common("metrics") | {
            "counts": {"inbound_inserted_total": 7, "ws_gap_risk_total": 2},
        }]
        expected.extend(common("runtime", "ERROR" if phase == "failed" else "INFO") | {
            "phase": phase, "error_code": "runtime_failed" if phase == "failed" else None,
        } for phase in phases)
        self.assertEqual(parsed(stream), expected)

    async def test_rejects_metric_labels_when_names_or_counts_are_not_fixed(self) -> None:
        """Given invalid dimensions/counts; When publishing; Then reject before any output."""
        cases = ((("event_private_id", 1),), (("inbound_inserted_total", -1),),
                 (("inbound_inserted_total", True),),
                 (("inbound_inserted_total", 1), ("inbound_inserted_total", 2)))
        for metrics in cases:
            stream = StringIO()
            with self.subTest(metrics=metrics):
                async with open_json_logger("INFO", stream=stream) as writer:
                    with self.assertRaises(ValueConstraintError):
                        await writer.publish((PollingReport("feed", "poll_ok"),),
                                             timestamp_ms=1234, metrics=metrics)
                self.assertEqual(stream.getvalue(), "")

    async def test_avoids_state_claims_when_failure_ack_has_no_final_state(self) -> None:
        """Given a zero-effect failure ack; When published; Then do not infer dead/retry/unknown."""
        stream = StringIO()

        async with open_json_logger("INFO", stream=stream) as writer:
            await writer.publish((RepositoryOutcome("finish_failure", 0),), timestamp_ms=1234)

        self.assertEqual(parsed(stream), [common("repository", "WARNING") | {
            "operation": "finish_failure", "affected": 0, "offered": None, "duplicates": None,
        }])

    async def test_distinguishes_severity_when_recovery_affects_zero_or_more_claims(self) -> None:
        """Given idle/actual recovery; When published; Then warn only for recovered claims."""
        for affected, level in ((0, "DEBUG"), (1, "WARNING"), (3, "WARNING")):
            stream = StringIO()
            with self.subTest(affected=affected):
                async with open_json_logger("DEBUG", stream=stream) as writer:
                    await writer.publish((RepositoryOutcome("recover_expired_claims", affected),),
                                         timestamp_ms=1234)

                self.assertEqual(parsed(stream), [common("repository", level) | {
                    "operation": "recover_expired_claims", "affected": affected,
                    "offered": None, "duplicates": None,
                }])

    async def test_counts_failures_when_flush_raises_known_io_error(self) -> None:
        """Given a failing flush; When published and closed; Then count each known I/O failure."""
        class FlushErrorStream(StringIO):
            def flush(self) -> None:
                raise OSError("private-flush-canary")

        stream = FlushErrorStream()
        async with open_json_logger("INFO", stream=stream) as writer:
            await writer.publish((), timestamp_ms=1234, phase="running")
            self.assertEqual(writer.failures, 1)
        self.assertEqual(writer.failures, 2)
        self.assertEqual(parsed(stream), [common("runtime") | {"phase": "running"}])

    async def test_uses_stderr_when_stream_is_omitted(self) -> None:
        """Given a default writer; When publishing; Then send JSON to the current stderr only."""
        stream = StringIO()

        with patch("sys.stderr", stream):
            async with open_json_logger("INFO") as writer:
                await writer.publish((), timestamp_ms=1234, phase="running")

        self.assertEqual(parsed(stream), [common("runtime") | {"phase": "running"}])

    async def test_preserves_outside_markers_when_owned_logger_is_active(self) -> None:
        """Given outside logger state; When writing JSON; Then leave all outside markers visible."""
        names = ("httpx", "httpcore.connection", "application.marker", "apprise")
        loggers = tuple(logging.getLogger(name) for name in names) + (logging.getLogger(),)
        with self.assertLogs(level="DEBUG") as captured:
            before = [(logger.level, logger.disabled, logger.propagate, tuple(logger.handlers),
                       tuple(logger.filters)) for logger in loggers]
            raise_exceptions = logging.raiseExceptions
            async with open_json_logger("DEBUG", stream=StringIO()) as writer:
                await writer.publish((), timestamp_ms=1234, phase="running")
                for logger in loggers[:-1]:
                    logger.warning("outside-%s", logger.name)
            self.assertEqual(before, [
                (logger.level, logger.disabled, logger.propagate, tuple(logger.handlers),
                 tuple(logger.filters)) for logger in loggers
            ])
            self.assertEqual(logging.raiseExceptions, raise_exceptions)

        self.assertEqual({record.getMessage() for record in captured.records},
                         {f"outside-{name}" for name in names})
