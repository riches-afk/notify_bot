import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.inbox import ExternalIdDedup
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.sqlite_polling import open_polling_storage
from tests.application.streaming_fixture import ReplaySource, StreamingFixture
from tests.application.ws_supervisor_fixture import batch


class StreamingLimitTests(StreamingFixture):
    async def rejected(self) -> None:
        self.iterator.steps.append(SourceBatch(
            events=(*batch("one").events, *batch("two").events),
            has_checkpoint=True, checkpoint="after",
        ))
        self.stream = ReplaySource(self.iterator)
        self.stream_factory.adapter = self.stream
        failed = asyncio.Event()

        def report(value: StreamReport) -> None:
            if value.code == "stream_failed":
                failed.set()

        self.stream_reports.on_emit = report
        async with self.scope() as session:
            await session.repository.commit_batch(BatchCommit(
                "live", SourceBatch(events=(), has_checkpoint=True, checkpoint="before"),
                self.parsed.snapshot.config_hash, ExternalIdDedup(),
            ))
            running = await self.start(session)
            try:
                await asyncio.wait_for(failed.wait(), 5)
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)

            self.assertEqual(await session.repository.get_checkpoint("live"), "before")
            self.assertEqual(self.clients.clients[0].sent, [])
            self.assertEqual(await session.repository.count_backlog(), 0)

    async def test_rejects_custom_stream_when_engine_event_cap_is_lower(self) -> None:
        """Given a lower engine byte cap; When ingesting a custom stream; Then reject atomically."""
        engine = self.parsed.config.engine.model_copy(update={"max_event_bytes": 1})
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "engine": engine,
        }))

        await self.rejected()

    async def test_rejects_custom_stream_when_engine_batch_cap_is_lower(self) -> None:
        """Given a lower engine batch cap; When ingesting a stream; Then reject atomically."""
        engine = self.parsed.config.engine.model_copy(update={"max_batch_events": 1})
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "engine": engine,
        }))

        await self.rejected()

    async def test_rejects_custom_stream_when_caller_event_cap_is_lower(self) -> None:
        """Given a lower caller byte cap; When ingesting a custom stream; Then reject atomically."""
        self.settings = replace(self.settings, max_event_bytes=1)

        await self.rejected()

    async def test_rejects_custom_stream_when_caller_batch_cap_is_lower(self) -> None:
        """Given a lower caller batch cap; When ingesting a stream; Then reject atomically."""
        self.settings = replace(self.settings, max_batch_events=1)

        await self.rejected()

    async def test_preserves_caller_storage_when_engine_caps_are_lower(self) -> None:
        """Given explicit storage settings; When reducing caps; Then keep one caller-selected DB."""
        self.settings = replace(self.settings, busy_timeout_ms=2345)
        engine = self.parsed.config.engine.model_copy(update={
            "max_event_bytes": 200, "max_batch_events": 2,
        })
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "engine": engine,
        }))

        with patch(
            "relay_engine.application.streaming.open_polling_storage", wraps=open_polling_storage,
        ) as storage:
            async with self.scope():
                self.assertEqual(storage.call_count, 1)
                self.assertEqual(storage.call_args.args[0], replace(
                    self.settings, max_event_bytes=200, max_batch_events=2,
                ))

        self.assertTrue(self.path.exists())
