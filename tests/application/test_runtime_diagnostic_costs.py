import asyncio
import json
from dataclasses import replace
from unittest.mock import Mock, patch

from relay_engine.application.diagnostics import NullDiagnostics
from relay_engine.application.lifecycle_diagnostics import LifecycleDiagnostics
from tests.application.runtime_clock_fixture import ManualClock
from tests.application.runtime_fixture import RuntimeFixture


class RuntimeDiagnosticCostsTests(RuntimeFixture):
    async def test_builds_no_metadata_when_info_runtime_starts_and_stops(self) -> None:
        """Given INFO; When running one heartbeat cycle; Then add no diagnostic clock or detail."""
        clock = ManualClock()
        monotonic = Mock(return_value=0.0)
        self.runtime._settings = replace(clock.settings(), monotonic=monotonic)
        with (patch("relay_engine.application.lifecycle_diagnostics.LifecycleDetail",
                    side_effect=AssertionError("disabled metadata")),
              patch("relay_engine.application.runtime_monitoring.LifecycleDetail",
                    side_effect=AssertionError("disabled metadata"))):
            running = await self.start_runtime()
            try:
                await asyncio.wait_for(clock.heartbeats.get(), 5)
            finally:
                self.runtime.stop()
                await asyncio.wait_for(running, 5)

        self.assertEqual(monotonic.call_count, 2)
        self.assertFalse(any(json.loads(line)["level"] == "DEBUG"
                             for line in self.log.getvalue().splitlines()))

    async def test_reads_no_clock_when_disabled_lifecycle_observer_receives_stages(self) -> None:
        """Given a disabled observer; When all timed stages are used; Then build no metadata."""
        clock = Mock(side_effect=AssertionError("disabled clock"))
        lifecycle = LifecycleDiagnostics(NullDiagnostics(), clock=clock)
        with patch("relay_engine.application.lifecycle_diagnostics.LifecycleDetail",
                   side_effect=AssertionError("disabled metadata")):
            started = lifecycle.begin("session")
            lifecycle.mark("session", since=started)
            lifecycle.mark("drained", since=123.0)

        self.assertIsNone(started)
        clock.assert_not_called()
