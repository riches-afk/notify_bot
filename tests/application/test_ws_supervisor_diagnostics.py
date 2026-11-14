import asyncio
from collections.abc import Callable
from dataclasses import replace
from unittest.mock import Mock, patch

from relay_engine.application.diagnostics import BufferedDiagnostics, NullDiagnostics
from relay_engine.application.ws_supervisor import WebSocketSupervisor
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.domain.polling import SourceError
from relay_engine.infrastructure.json_diagnostics import diagnostic_line
from tests.application.source_runner_fixture import ControlledPollingInbox
from tests.application.ws_supervisor_fixture import (
    StreamIterator,
    StreamSource,
    WsSupervisorFixture,
    batch,
)


class WsSupervisorDiagnosticTests(WsSupervisorFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.diagnostics = BufferedDiagnostics("run", clock=lambda: self.now)
        self.repository = ControlledPollingInbox(self.inbox)

    def observed_supervisor(
        self, diagnostics: DiagnosticObserver | None = None,
        monotonic: Callable[[], float] = lambda: 0.0,
    ) -> WebSocketSupervisor:
        supervisor = WebSocketSupervisor(
            self.source, self.repository, self.binding,
            backlog_soft_limit=10, backlog_hard_limit=20, on_committed=self.notify,
            reporter=self.reports, jitter=lambda: 1.25, wait=self.wait,
            diagnostics=self.diagnostics if diagnostics is None else diagnostics,
            monotonic=monotonic,
        )
        self.supervisors.append(supervisor)
        return supervisor

    async def test_records_batches_and_duplicates_when_stream_commits_twice(self) -> None:
        """Given duplicate batches; When consumed; Then trace offered and inserted facts."""
        self.iterator.steps = [batch(), batch()]
        supervisor = self.observed_supervisor()
        self.reports.on_emit = lambda report: (
            supervisor.stop() if len(self.notifications) == 2 else None
        )

        await asyncio.wait_for(supervisor.run(), 5)

        records = self.diagnostics.drain_records()
        frames = [record.detail for record in records
                  if record.detail.stage == "frame" and record.detail.outcome == "succeeded"]
        commits = [record.detail for record in records if record.detail.stage == "commit"]
        self.assertEqual([detail.measurements.item_count for detail in frames], [1, 1])
        self.assertEqual([(detail.outcome, detail.reason, detail.measurements.item_count)
                          for detail in commits], [
            ("started", None, 1), ("succeeded", None, 1),
            ("started", None, 1), ("succeeded", None, 0), ("skipped", "duplicate", 1),
        ])
        self.assertEqual(self.repository.results, [1, 0])

    async def test_avoids_handshake_ack_when_first_advance_is_still_pending(self) -> None:
        """Given a lazy stream; When first advance blocks; Then connect is only an attempt."""
        self.iterator.steps = []
        supervisor = self.observed_supervisor()
        running = self.start(supervisor)

        await asyncio.wait_for(self.iterator.idle.wait(), 5)
        before_stop = self.diagnostics.drain_records()
        supervisor.stop()
        await asyncio.wait_for(running, 5)

        self.assertEqual([(record.detail.stage, record.detail.outcome) for record in before_stop],
                         [("connect", "started"), ("frame", "started")])
        after_stop = self.diagnostics.drain_records()
        self.assertEqual([(record.detail.stage, record.detail.outcome, record.detail.reason)
                          for record in after_stop], [("frame", "cancelled", "shutdown")])
        self.assertEqual(self.notifications, [])

    async def test_records_retry_when_stream_ends_before_first_batch(self) -> None:
        """Given an empty stream; When reconnect is scheduled; Then trace no fabricated success."""
        self.iterator.steps = [StopAsyncIteration()]
        supervisor = self.observed_supervisor()

        def finish() -> bool:
            supervisor.stop()
            return True

        self.wait.on_wait = finish

        await asyncio.wait_for(supervisor.run(), 5)

        records = self.diagnostics.drain_records()
        self.assertEqual([(record.detail.stage, record.detail.outcome, record.detail.reason)
                          for record in records], [
            ("connect", "started", None), ("frame", "started", None),
            ("frame", "skipped", "disconnect"), ("reconnect", "started", "retry"),
        ])
        self.assertEqual(self.wait.delays, [1.25])

    async def test_preserves_fixed_reason_when_stream_advance_fails(self) -> None:
        """Given a secret-bearing expected failure; When advancing; Then emit only fixed codes."""
        error = SourceError("request")
        error.__cause__ = RuntimeError("raw-sdk-wss-authorization-canary")
        self.source = StreamSource(StreamIterator(error))
        supervisor = self.observed_supervisor()

        def finish() -> bool:
            supervisor.stop()
            return True

        self.wait.on_wait = finish

        await asyncio.wait_for(supervisor.run(), 5)

        records = self.diagnostics.drain_records()
        failures = [record.detail for record in records if record.detail.outcome == "failed"]
        self.assertEqual([(detail.stage, detail.reason) for detail in failures],
                         [("frame", "request")])
        self.assertNotIn("raw-sdk-wss-authorization-canary", "".join(map(diagnostic_line, records)))
        self.assertEqual(self.repository.commits, [])

    async def test_records_backlog_when_pressure_pauses_then_resumes(self) -> None:
        """Given initial pressure; When drained; Then trace measured backlog before opening."""
        self.repository.backlog = 10
        supervisor = self.observed_supervisor()

        def drain() -> bool:
            self.assertEqual(self.source.opened, [])
            self.repository.backlog = 0
            return True

        self.wait.on_wait = drain
        self.reports.on_emit = lambda report: (
            supervisor.stop() if report.code == "stream_ok" else None
        )

        await asyncio.wait_for(supervisor.run(), 5)

        pressure = [record.detail for record in self.diagnostics.drain_records()
                    if record.detail.stage == "backpressure"]
        self.assertEqual([(detail.outcome, detail.reason, detail.measurements.item_count)
                          for detail in pressure],
                         [("skipped", "backpressure", 10), ("succeeded", None, 0)])

    async def test_skips_diagnostic_work_when_debug_is_disabled(self) -> None:
        """Given disabled DEBUG; When streaming; Then skip correlation and clocks."""
        clock = Mock(side_effect=AssertionError("disabled diagnostic clock"))
        observer = NullDiagnostics()
        supervisor = self.observed_supervisor(observer, clock)
        self.reports.on_emit = lambda report: (
            supervisor.stop() if report.code == "stream_ok" else None
        )

        with patch("relay_engine.application.acquisition_diagnostics.DiagnosticCorrelation",
                   side_effect=AssertionError("disabled correlation")):
            await asyncio.wait_for(supervisor.run(), 5)

        clock.assert_not_called()
        self.assertEqual(self.repository.results, [1])

    async def test_omits_long_source_id_when_stream_ingestion_succeeds(self) -> None:
        """Given a valid long configured ID; When streaming; Then keep records without that ID."""
        self.binding = replace(self.binding, source_id="source_" + "x" * 65)
        supervisor = self.observed_supervisor()
        self.reports.on_emit = lambda report: (
            supervisor.stop() if report.code == "stream_ok" else None
        )

        await asyncio.wait_for(supervisor.run(), 5)

        records = self.diagnostics.drain_records()
        self.assertGreater(len(records), 0)
        self.assertTrue(all(record.correlation.source_id is None for record in records))
        self.assertEqual(self.diagnostics.dropped, 0)
        self.assertEqual(self.repository.results, [1])
