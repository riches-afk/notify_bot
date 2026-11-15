import asyncio
from dataclasses import dataclass, replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.diagnostics import BufferedDiagnostics
from relay_engine.domain.diagnostics import (
    AcquisitionDetail,
    DeliveryDetail,
    DiagnosticCorrelation,
    DiagnosticMeasurements,
    IngestDetail,
    LifecycleDetail,
    MaintenanceDetail,
    RoutingDetail,
)
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.json_log_format import LogLevel
from relay_engine.infrastructure.json_logging import open_json_logger
from tests.infrastructure.test_json_logging import parsed
from tests.infrastructure.test_json_logging_file import UntouchedStream
from tests.infrastructure.test_json_logging_lifecycle import HeldStream, turn


@dataclass(frozen=True, slots=True)
class PrivateRouting(RoutingDetail):
    payload: str = "https://private.invalid/auth-body-checkpoint"

    def __repr__(self) -> str:
        raise AssertionError("arbitrary diagnostic formatting is forbidden")


class JsonDiagnosticsTests(IsolatedAsyncioTestCase):
    async def test_filters_debug_when_each_threshold_is_configured(self) -> None:
        """Given each threshold; When DEBUG is published; Then only DEBUG admits the record."""
        levels: tuple[LogLevel, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1234)
        diagnostics.emit(LifecycleDetail("running"))
        records = diagnostics.drain_records()

        for level in levels:
            with self.subTest(level=level):
                stream = StringIO()
                async with open_json_logger(level, stream=stream) as writer:
                    await writer.publish_diagnostics(records)
                self.assertEqual(len(parsed(stream)), int(level == "DEBUG"))

    async def test_writes_file_only_when_private_details_are_published(self) -> None:
        """Given private state; When using a file; Then write only bounded safe JSON."""
        diagnostics = BufferedDiagnostics("run_one", clock=lambda: 1234)
        correlation = DiagnosticCorrelation(
            source_id="feed", event_id="event", route_id="route", target_id="target",
            delivery_id="delivery", processor_id="processor", attempt_no=2,
        )
        for detail in (LifecycleDetail("running"), AcquisitionDetail("fetch"),
                       IngestDetail("commit"), PrivateRouting("processor"),
                       DeliveryDetail("send"), MaintenanceDetail("retention")):
            diagnostics.emit(detail, correlation=correlation)
        input_records = tuple(
            replace(record, detail=PrivateRouting("processor"))
            if isinstance(record.detail, RoutingDetail) else record
            for record in diagnostics.drain_records()
        )
        contents: list[str] = []
        with TemporaryDirectory() as directory:
            for supplied in (False, True):
                log = Path(directory) / f"{supplied}.jsonl"
                stream, stderr = UntouchedStream(), UntouchedStream()
                with self.subTest(supplied=supplied), patch("sys.stderr", stderr):
                    async with open_json_logger("DEBUG", stream=stream if supplied else None,
                                                log_file=str(log)) as writer:
                        await writer.publish_diagnostics(input_records)

                    contents.append(log.read_text(encoding="utf-8"))
                    self.assertEqual(writer.failures, 0)
                    self.assertEqual(stream.getvalue(), "")
                    self.assertEqual(stderr.getvalue(), "")
                    self.assertFalse(stream.closed)
                    self.assertFalse(stderr.closed)
        for content in contents:
            records = parsed(StringIO(content))
            self.assertEqual(
                [record["component"] for record in records],
                ["lifecycle", "acquisition", "ingest", "routing", "delivery", "maintenance"],
            )
            for record in records:
                self.assertEqual(record["level"], "DEBUG")
                self.assertEqual(record["timestamp_utc"], "1970-01-01T00:00:01.234Z")
                self.assertEqual((record["run_id"], record["event_id"]), ("run_one", "event"))
            self.assertNotIn("private.invalid", content)
            self.assertTrue(all(len(line.encode()) + 1 <= 4096
                                 for line in content.splitlines()))

    async def test_rejects_unbounded_fields_when_runtime_values_are_tampered(self) -> None:
        """Given poisoned typed records; When published; Then drop without serializing secrets."""
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1)
        diagnostics.emit(LifecycleDetail("running"))
        records = diagnostics.drain_records()
        object.__setattr__(records[0].correlation, "source_id", "https://private/" + "x" * 10000)
        stream = StringIO()

        async with open_json_logger("DEBUG", stream=stream) as writer:
            await writer.publish_diagnostics(records)
            self.assertEqual(writer.diagnostics_dropped, 1)

        self.assertEqual(stream.getvalue(), "")

    async def test_bounds_batch_when_diagnostics_exceed_the_buffer_limit(self) -> None:
        """Given an excessive batch; When published; Then reject before output."""
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1)
        diagnostics.emit(LifecycleDetail("running"))
        records = diagnostics.drain_records() * 1025
        stream = StringIO()

        async with open_json_logger("DEBUG", stream=stream) as writer:
            with self.assertRaises(ValueConstraintError):
                await writer.publish_diagnostics(records)

        self.assertEqual(stream.getvalue(), "")

    async def test_drains_debug_when_publish_is_cancelled_repeatedly(self) -> None:
        """Given a held DEBUG write; When cancelled twice; Then retain ownership until drain."""
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1)
        diagnostics.emit(DeliveryDetail("send", measurements=DiagnosticMeasurements(duration_ms=9)))
        stream = HeldStream()
        async with open_json_logger("DEBUG", stream=stream) as writer:
            task = asyncio.create_task(writer.publish_diagnostics(diagnostics.drain_records()))
            try:
                await asyncio.wait_for(stream.entered.wait(), 5)
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done())
                stream.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                stream.release.set()
                await asyncio.gather(task, return_exceptions=True)

        self.assertEqual(parsed(stream)[0]["duration_ms"], 9)

    async def test_skips_formatter_when_debug_is_disabled(self) -> None:
        """Given INFO; When supplied DEBUG records; Then skip validation/encoding entirely."""
        diagnostics = BufferedDiagnostics("run", clock=lambda: 1)
        diagnostics.emit(LifecycleDetail("running"))
        records = diagnostics.drain_records()
        stream = StringIO()
        target = "relay_engine.infrastructure.json_logging.diagnostic_line"

        with patch(target, side_effect=AssertionError("disabled formatter invoked")) as formatter:
            async with open_json_logger("INFO", stream=stream) as writer:
                await writer.publish_diagnostics(records)

        formatter.assert_not_called()
        self.assertEqual(stream.getvalue(), "")

    async def test_bounds_encoded_record_when_every_safe_field_is_at_its_maximum(self) -> None:
        """Given maximal bounded fields; When encoded; Then keep the complete JSON below 4KiB."""
        identity = "x" * 64
        maximum = 2**63 - 1
        diagnostics = BufferedDiagnostics(identity, clock=lambda: 253402300799999)
        diagnostics.emit(DeliveryDetail("send", measurements=DiagnosticMeasurements(
            duration_ms=maximum, item_count=maximum, byte_count=maximum,
            content_kind="json", changed=True,
        )), correlation=DiagnosticCorrelation(
            identity, identity, identity, identity, identity, identity, maximum,
        ))
        stream = StringIO()

        async with open_json_logger("DEBUG", stream=stream) as writer:
            await writer.publish_diagnostics(diagnostics.drain_records())

        self.assertEqual(parsed(stream)[0]["run_id"], identity)
        self.assertLessEqual(len(stream.getvalue().encode()), 4096)
