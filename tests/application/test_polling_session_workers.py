import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.domain.inbox import ExternalIdDedup
from relay_engine.domain.models import SourceBatch, SourceEvent, TextContent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.repository import BatchCommit
from tests.application.dispatcher_fixture import dispatch_snapshot
from tests.application.polling_fixture import PollingFixture


class PollingWorkerTests(PollingFixture):
    async def test_isolates_sources_when_one_fetch_and_its_duplicate_are_active(self) -> None:
        """Given two Sources; When one blocks and overlaps; Then the other commits and sends."""
        config = self.parsed.config
        config = config.model_copy(update={
            "sources": (*config.sources, config.sources[0].model_copy(update={"id": "other"})),
            "routes": (config.routes[0].model_copy(update={"source_ids": ("feed", "other")}),),
        })
        self.parsed = replace(self.parsed, config=config, snapshot=dispatch_snapshot(config))
        async with self.scope() as session:
            source = self.sources.sources[0]
            source.release.clear()
            running = await self.start(session)
            first = asyncio.create_task(self.scheduler.jobs[0].operation())
            try:
                await asyncio.wait_for(source.entered.wait(), 5)

                await asyncio.wait_for(self.scheduler.jobs[0].operation(), 5)
                await asyncio.wait_for(self.scheduler.jobs[1].operation(), 5)
                await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)

                self.assertFalse(first.done())
                self.assertEqual(source.checkpoints, [None])
                self.assertEqual(await session.repository.get_checkpoint("other"), "next-page")
            finally:
                source.release.set()
                await asyncio.wait_for(first, 5)
                session.stop()
                await asyncio.wait_for(running, 5)

    async def test_keeps_periodic_workers_active_when_a_poll_is_blocked(self) -> None:
        """Given a held poll; When work appears without notify; Then periodic scans send it."""
        async with self.scope() as session:
            source = self.sources.sources[0]
            source.release.clear()
            running = await self.start(session)
            callback = asyncio.create_task(self.scheduler.jobs[0].operation())
            try:
                await asyncio.wait_for(source.entered.wait(), 5)
                batch = SourceBatch(events=(SourceEvent(
                    external_id="durable-work", content=TextContent(text="periodic"),
                ),))

                await session.repository.commit_batch(BatchCommit(
                    "feed", batch, self.parsed.snapshot.config_hash, ExternalIdDedup(),
                ))
                request = await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)

                self.assertEqual(request.content, TextContent(text="periodic"))
                self.assertFalse(callback.done())
            finally:
                source.release.set()
                await asyncio.wait_for(callback, 5)
                session.stop()
                await asyncio.wait_for(running, 5)

    async def test_continues_after_report_when_source_returns_expected_error(self) -> None:
        """Given a typed fetch error; When a later poll retries; Then the pipeline stays live."""
        async with self.scope() as session:
            source = self.sources.sources[0]
            source.error = SourceError("response")
            running = await self.start(session)
            try:
                await self.scheduler.jobs[0].operation()
                report = await asyncio.wait_for(self.reports.queue.get(), 5)
                self.assertEqual((report.code, report.reason), ("poll_failed", "response"))
                self.assertFalse(running.done())
                source.error = None

                await self.scheduler.jobs[0].operation()
                await asyncio.wait_for(self.clients.clients[0].requests.get(), 5)
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)

    async def test_reports_timeout_only_after_drain_when_fetch_deadline_expires(self) -> None:
        """Given a gated fetch; When its deadline expires; Then drain before reporting safely."""
        deadlines: list[asyncio.Timeout] = []
        original = asyncio.timeout

        def timeout(seconds: float) -> asyncio.Timeout:
            result = original(seconds)
            if seconds == self.parsed.config.sources[0].timeout_seconds:
                deadlines.append(result)
            return result

        async with self.scope() as session:
            source = self.sources.sources[0]
            source.release.clear()
            running = await self.start(session)
            with patch("relay_engine.application.source_runner.asyncio.timeout", timeout):
                callback = asyncio.create_task(self.scheduler.jobs[0].operation())
                try:
                    await asyncio.wait_for(source.entered.wait(), 5)

                    deadlines[0].reschedule(asyncio.get_running_loop().time())
                    await asyncio.wait_for(source.cancelled.wait(), 5)

                    self.assertFalse(callback.done())
                    self.assertEqual(self.reports.items, [])
                    source.release.set()
                    await asyncio.wait_for(callback, 5)
                    report = await asyncio.wait_for(self.reports.queue.get(), 5)
                    self.assertEqual((report.code, report.reason), ("fetch_timeout", None))
                    self.assertIsNone(await session.repository.get_checkpoint("feed"))
                    self.assertFalse(running.done())
                finally:
                    source.release.set()
                    await asyncio.gather(callback, return_exceptions=True)
                    session.stop()
                    await asyncio.wait_for(running, 5)
