import asyncio
import json
from dataclasses import replace
from io import StringIO

from relay_engine.application.diagnostics import NullDiagnostics
from relay_engine.domain.diagnostics import DiagnosticMeasurements, MaintenanceDetail
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner, read_runtime_snapshot
from tests.application.dispatcher_fixture import dispatch_snapshot
from tests.application.runtime_clock_fixture import ManualClock
from tests.application.runtime_fixture import RuntimeFixture
from tests.infrastructure.test_json_logging_lifecycle import HeldStream, turn


class FinalDebugStream(HeldStream):
    def write(self, value: str) -> int:
        if '"stage":"drained"' in value:
            self.hold()
        return StringIO.write(self, value)


class RuntimeDiagnosticsTests(RuntimeFixture):
    def enable_debug(self) -> None:
        config = self.parsed.config.model_copy(update={
            "engine": self.parsed.config.engine.model_copy(update={"log_level": "DEBUG"}),
        })
        self.parsed = replace(self.parsed, config=config, snapshot=dispatch_snapshot(config))
        self.check.return_value = self.parsed

    async def test_drains_final_debug_when_runtime_stops_before_next_heartbeat(self) -> None:
        """Given a legacy injected factory; When stopped between ticks; Then flush final DEBUG."""
        self.enable_debug()
        clock = ManualClock()
        self.runtime._settings = clock.settings()
        running = await self.start_runtime()
        try:
            interval = await asyncio.wait_for(clock.heartbeats.get(), 5)
            clock.advance(interval)
            await asyncio.wait_for(clock.heartbeats.get(), 5)
            services = self.runtime._services
            assert services is not None
            occurred = clock.now
            services.diagnostics.emit(MaintenanceDetail(
                "retention", measurements=DiagnosticMeasurements(duration_ms=11, item_count=3),
            ))
            clock.now += 999
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)

        records = [record for record in map(json.loads, self.log.getvalue().splitlines())
                   if "stage" in record or "run_id" in record]
        self.assertTrue(all(record["level"] == "DEBUG" for record in records))
        lifecycle = [record["stage"] for record in records if record["component"] == "lifecycle"]
        self.assertEqual(lifecycle, [
            "beginning", "configuration", "session", "session", "preflight", "running",
            "stopping", "admission_closed", "cleanup", "cleanup", "drained",
        ])
        retained = next(record for record in records if record["component"] == "maintenance")
        self.assertEqual(retained["timestamp_ms"], occurred)
        snapshot = await read_runtime_snapshot(self.path)
        assert snapshot is not None
        self.assertTrue(all(record["run_id"] == snapshot.run_id for record in records))
        self.assertEqual(services.diagnostics.drain_records(), ())

    async def test_uses_null_observer_when_debug_is_not_configured(self) -> None:
        """Given INFO Runtime; When started and stopped; Then retain the disabled fast path."""
        running = await self.start_runtime()
        try:
            services = self.runtime._services
            assert services is not None
            self.assertIsInstance(services.diagnostics, NullDiagnostics)
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)

        self.assertFalse(any(json.loads(line)["level"] == "DEBUG"
                             for line in self.log.getvalue().splitlines()))

    async def test_holds_owner_when_final_debug_write_is_cancelled_repeatedly(self) -> None:
        """Given held final DEBUG; When the caller cancels; Then retain ownership through drain."""
        self.enable_debug()
        stream = FinalDebugStream()
        self.log = stream
        running = await self.start_runtime()
        self.runtime.stop()
        try:
            await asyncio.wait_for(stream.entered.wait(), 5)
            for _ in range(2):
                running.cancel()
                await turn()
                self.assertFalse(running.done())
            with self.assertRaises(RuntimeStateError):
                async with open_runtime_owner(self.path):
                    self.fail("owner released before final DEBUG drain")
        finally:
            stream.release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(running, 5)

        lifecycle = [json.loads(line)["stage"] for line in self.log.getvalue().splitlines()
                     if json.loads(line)["component"] == "lifecycle"]
        self.assertEqual(lifecycle[-1], "drained")
