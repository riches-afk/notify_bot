import asyncio
from collections.abc import Callable
from dataclasses import replace
from unittest.mock import Mock, patch

from relay_engine.application.diagnostics import BufferedDiagnostics, NullDiagnostics
from relay_engine.application.source_runner import SourceRunner
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.domain.diagnostics import AcquisitionDetail, IngestDetail
from relay_engine.domain.models import SourceBatch, SourceEvent, TextContent
from relay_engine.domain.polling import SourceError
from relay_engine.infrastructure.json_diagnostics import diagnostic_line
from tests.application.source_runner_fixture import DrainingSource, SourceRunnerFixture


class SourceRunnerDiagnosticTests(SourceRunnerFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.diagnostics = BufferedDiagnostics("run", clock=lambda: self.now)

    def observed_runner(
        self, diagnostics: DiagnosticObserver | None = None,
        monotonic: Callable[[], float] = lambda: 0.0,
    ) -> SourceRunner:
        return SourceRunner(
            self.source, self.repository, self.binding,
            backlog_soft_limit=10, backlog_hard_limit=20,
            on_committed=lambda: self.notifications.append("committed"), reporter=self.reports,
            diagnostics=self.diagnostics if diagnostics is None else diagnostics,
            monotonic=monotonic,
        )

    async def test_measures_offered_inserted_and_duplicates_when_fetch_commits(self) -> None:
        """Given duplicate events and a checkpoint; When polled; Then trace only measured facts."""
        self.source.batch = SourceBatch(
            events=self.source.batch.events * 2, has_checkpoint=True, checkpoint=None,
        )
        ticks = iter((1.0, 1.25, 2.0, 2.5))

        await self.observed_runner(monotonic=lambda: next(ticks)).run_once()

        records = self.diagnostics.drain_records()
        self.assertEqual([(record.detail.stage, record.detail.outcome) for record in records], [
            ("fetch", "started"), ("fetch", "succeeded"), ("admit", "succeeded"),
            ("commit", "started"), ("commit", "succeeded"), ("commit", "skipped"),
        ])
        self.assertEqual([record.detail.measurements.item_count for record in records],
                         [None, 2, 2, 2, 1, 1])
        self.assertEqual(records[1].detail.measurements.duration_ms, 250)
        self.assertEqual(records[4].detail.measurements.duration_ms, 500)
        self.assertEqual(records[2].detail.reason, "checkpoint")
        self.assertEqual(records[5].detail.reason, "duplicate")
        self.assertTrue(all(record.correlation.source_id == "feed" for record in records))
        self.assertEqual(self.repository.results, [1])

    async def test_preserves_failure_code_when_fetch_has_private_expected_error(self) -> None:
        """Given an expected error with a secret cause; When polled; Then emit only its code."""
        error = SourceError("decode")
        error.__cause__ = RuntimeError("raw-sdk-authorization-canary")
        self.source.error = error

        await self.observed_runner().run_once()

        records = self.diagnostics.drain_records()
        self.assertEqual([(record.detail.stage, record.detail.outcome, record.detail.reason)
                          for record in records],
                         [("fetch", "started", None), ("fetch", "failed", "decode")])
        self.assertNotIn("raw-sdk-authorization-canary", "".join(map(diagnostic_line, records)))
        self.assertEqual(self.repository.commits, [])

    async def test_reports_timeout_when_fetch_deadline_expires_after_drain(self) -> None:
        """Given a blocked fetch; When its deadline expires; Then trace timeout without ingest."""
        source = DrainingSource()
        self.source = source
        runner = self.observed_runner()
        deadlines: list[asyncio.Timeout] = []
        original = asyncio.timeout

        def timeout(seconds: float) -> asyncio.Timeout:
            deadline = original(seconds)
            deadlines.append(deadline)
            return deadline

        with patch("relay_engine.application.source_runner.asyncio.timeout", timeout):
            running = asyncio.create_task(runner.run_once())
            try:
                await asyncio.wait_for(source.entered.wait(), 5)
                deadlines[0].reschedule(asyncio.get_running_loop().time())
                await asyncio.wait_for(source.cancel_requested.wait(), 5)
            finally:
                source.release.set()
                await asyncio.wait_for(running, 5)

        records = self.diagnostics.drain_records()
        self.assertEqual(records[-1].detail, AcquisitionDetail(
            "fetch", "failed", "timeout", records[-1].detail.measurements,
        ))
        self.assertFalse(any(isinstance(record.detail, IngestDetail) for record in records))

    async def test_observes_pressure_and_resume_when_backlog_changes(self) -> None:
        """Given soft pressure; When ticks pause then resume; Then retain the actual backlog."""
        runner = self.observed_runner()

        self.repository.backlog = 10
        await runner.run_once()
        self.repository.backlog = 9
        await runner.run_once()

        pressure = [record.detail for record in self.diagnostics.drain_records()
                    if record.detail.stage == "backpressure"]
        self.assertEqual([(detail.outcome, detail.reason, detail.measurements.item_count)
                          for detail in pressure],
                         [("skipped", "backpressure", 10), ("succeeded", None, 9)])
        self.assertEqual(len(self.source.checkpoints), 1)

    async def test_skips_diagnostic_work_when_observer_is_disabled(self) -> None:
        """Given disabled DEBUG; When a batch commits; Then read no diagnostic clock or metadata."""
        clock = Mock(side_effect=AssertionError("disabled diagnostic clock"))
        observer = NullDiagnostics()

        with patch("relay_engine.application.acquisition_diagnostics.DiagnosticCorrelation",
                   side_effect=AssertionError("disabled correlation")):
            await self.observed_runner(observer, clock).run_once()

        clock.assert_not_called()
        self.assertEqual(observer.drain_records(), ())
        self.assertEqual(self.repository.results, [1])

    async def test_omits_long_configured_id_when_normal_ingestion_succeeds(self) -> None:
        """Given a valid long source ID; When polled; Then omit correlation without rejection."""
        self.binding = replace(self.binding, source_id="source_" + "x" * 65)

        await self.observed_runner().run_once()

        records = self.diagnostics.drain_records()
        self.assertGreater(len(records), 0)
        self.assertTrue(all(record.correlation.source_id is None for record in records))
        self.assertEqual(self.diagnostics.dropped, 0)
        self.assertEqual(self.repository.results, [1])

    async def test_redacts_batch_values_when_batch_fields_are_private(self) -> None:
        """Given private batch fields; When committed; Then expose presence/counts only."""
        canaries = ("payload-canary", "external-id-canary", "attribute-canary",
                    "https://private.invalid/auth-canary", "checkpoint-canary")
        self.source.batch = SourceBatch(events=(SourceEvent(
            external_id=canaries[1], content=TextContent(text=canaries[0]),
            attributes={"private": canaries[2], "url": canaries[3]},
        ),), has_checkpoint=True, checkpoint=canaries[4])

        await self.observed_runner().run_once()

        records = self.diagnostics.drain_records()
        encoded = "".join(map(diagnostic_line, records))
        for canary in canaries:
            self.assertNotIn(canary, encoded)
        admitted = [record.detail for record in records if record.detail.stage == "admit"]
        self.assertEqual([detail.reason for detail in admitted], ["checkpoint"])
