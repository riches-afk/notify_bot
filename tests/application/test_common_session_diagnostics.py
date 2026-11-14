import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.diagnostics import BufferedDiagnostics, NullDiagnostics
from relay_engine.application.polling import open_polling
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.diagnostics import (
    AcquisitionDetail,
    DeliveryDetail,
    IngestDetail,
    LifecycleDetail,
    RoutingDetail,
)
from tests.application.polling_fixture import PollingFixture
from tests.application.streaming_fixture import StreamingFixture
from tests.application.ws_supervisor_fixture import batch


class PollingDiagnosticCompositionTests(PollingFixture):
    async def test_forwards_observer_when_explicit_polling_is_driven(self) -> None:
        """Given an explicit observer; When driving a real inbox; Then every phase is observed."""
        diagnostics = BufferedDiagnostics("polling-run", clock=lambda: 123)
        logfile = self.path.with_suffix(".log")
        config = self.parsed.config
        self.parsed = replace(self.parsed, config=config.model_copy(update={
            "engine": config.engine.model_copy(update={
                "log_level": "DEBUG", "log_file": str(logfile),
            }),
        }))
        before = asyncio.all_tasks()

        async with open_polling(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
            registry=self.registry, scheduler_factory=self.scheduler.factory,
            diagnostics=diagnostics,
        ) as session:
            self.assertEqual(asyncio.all_tasks(), before)
            self.assertFalse(self.scheduler.started.is_set())
            self.assertEqual(self.sources.sources[0].checkpoints, [])
            self.assertEqual(self.clients.clients[0].sent, [])
            self.assertEqual(diagnostics.drain_records(), ())
            self.assertEqual(await session.repository.load_snapshot(
                self.parsed.snapshot.config_hash,
            ), self.parsed.snapshot)
            await self.scheduler.jobs[0].operation()
            self.assertEqual(await session._router.run_once(), 1)
            self.assertEqual(await session._dispatcher.run_once(), 1)
            self.assertEqual(await session.repository.count_backlog(), 0)

        records = diagnostics.drain_records()
        self.assertEqual({type(record.detail) for record in records},
                         {AcquisitionDetail, IngestDetail, RoutingDetail,
                          DeliveryDetail, LifecycleDetail})
        self.assertEqual({record.run_id for record in records}, {"polling-run"})
        self.assertEqual(records[-1].detail.stage, "drained")
        self.assertEqual(len(self.clients.clients[0].sent), 1)
        self.assertFalse(logfile.exists())
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_skips_diagnostics_when_polling_has_no_observer(self) -> None:
        """Given default INFO without observer; When explicitly driven; Then tracing stays off."""
        config = self.parsed.config
        self.parsed = replace(self.parsed, config=config.model_copy(update={
            "engine": config.engine.model_copy(update={"log_file": str(self.path) + ".log"}),
        }))
        with patch("relay_engine.application.routing_worker.RoutingDiagnostics",
                   side_effect=AssertionError("disabled routing trace")):
            async with self.scope() as session:
                await self.scheduler.jobs[0].operation()
                await session._router.run_once()
                await session._dispatcher.run_once()
                self.assertEqual(await session.repository.count_backlog(), 0)
                self.assertFalse(session._router._diagnostics.enabled)
                self.assertFalse(session._sources[0]._diagnostics._observer.enabled)
                self.assertFalse(session._dispatcher._diagnostics._observer.enabled)
                self.assertFalse(session._lifecycle._diagnostics.observer.enabled)
        self.assertEqual(tuple(self.path.parent.glob("*.log")), ())


class StreamingDiagnosticCompositionTests(StreamingFixture):
    async def test_forwards_observer_when_mixed_session_runs(self) -> None:
        """Given HTTP/WSS and one observer; When run explicitly; Then all phases share it."""
        diagnostics = BufferedDiagnostics("streaming-run", clock=lambda: 123)
        config = self.parsed.config
        self.parsed = replace(self.parsed, config=config.model_copy(update={
            "engine": config.engine.model_copy(update={
                "log_level": "DEBUG", "log_file": str(self.path) + ".log",
            }),
        }))
        self.iterator.steps.append(batch())
        before = asyncio.all_tasks()

        async with open_streaming(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
            stream_reporter=self.stream_reports, registry=self.registry,
            scheduler_factory=self.scheduler.factory, diagnostics=diagnostics,
        ) as session:
            self.assertEqual(asyncio.all_tasks(), before)
            self.assertEqual(self.stream.checkpoints, [])
            self.assertEqual(self.sources.sources[0].checkpoints, [])
            self.assertEqual(self.clients.clients[0].sent, [])
            self.assertEqual(diagnostics.drain_records(), ())
            self.assertEqual(await session.repository.load_snapshot(
                self.parsed.snapshot.config_hash,
            ), self.parsed.snapshot)
            running = await self.start(session)
            try:
                await self.scheduler.jobs[0].operation()
                for _ in range(2):
                    await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)
            self.assertEqual(await session.repository.count_backlog(), 0)

        records = diagnostics.drain_records()
        self.assertEqual({type(record.detail) for record in records},
                         {AcquisitionDetail, IngestDetail, RoutingDetail,
                          DeliveryDetail, LifecycleDetail})
        self.assertEqual({record.run_id for record in records}, {"streaming-run"})
        self.assertEqual({record.correlation.source_id for record in records
                          if isinstance(record.detail, IngestDetail)}, {"feed", "live"})
        self.assertTrue(any(record.detail.stage == "connect" for record in records))
        self.assertEqual(records[-1].detail.stage, "drained")
        self.assertEqual(tuple(self.path.parent.glob("*.log")), ())
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_skips_diagnostics_when_streaming_observer_is_disabled(self) -> None:
        """Given an explicit disabled observer; When mixed work drains; Then no DEBUG is built."""
        diagnostics = NullDiagnostics()
        self.iterator.steps.append(batch())
        with patch("relay_engine.application.routing_worker.RoutingDiagnostics",
                   side_effect=AssertionError("disabled routing trace")):
            async with open_streaming(
                self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
                stream_reporter=self.stream_reports, registry=self.registry,
                scheduler_factory=self.scheduler.factory, diagnostics=diagnostics,
            ) as session:
                running = await self.start(session)
                try:
                    await self.scheduler.jobs[0].operation()
                    for _ in range(2):
                        await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)
                finally:
                    session.stop()
                    await asyncio.wait_for(running, 5)
                self.assertEqual(await session.repository.count_backlog(), 0)
        self.assertEqual(diagnostics.drain_records(), ())
        self.assertEqual(tuple(self.path.parent.glob("*.log")), ())

    async def test_stays_inert_when_streaming_has_no_observer(self) -> None:
        """Given default INFO; When opening mixed composition; Then no tracing or work starts."""
        before = asyncio.all_tasks()

        async with self.scope() as session:
            self.assertEqual(asyncio.all_tasks(), before)
            self.assertFalse(session._router._diagnostics.enabled)
            self.assertFalse(session._sources[0]._diagnostics._observer.enabled)
            self.assertFalse(session._supervisors[0]._diagnostics._observer.enabled)
            self.assertFalse(session._dispatcher._diagnostics._observer.enabled)
            self.assertFalse(session._lifecycle._diagnostics.observer.enabled)
            self.assertEqual(self.stream.checkpoints, [])
            self.assertEqual(self.sources.sources[0].checkpoints, [])
            self.assertEqual(self.clients.clients[0].sent, [])

        self.assertEqual(tuple(self.path.parent.glob("*.log")), ())
