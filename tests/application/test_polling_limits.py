import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.inbox import ExternalIdDedup
from relay_engine.domain.models import JsonValue, SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config_schema import StrictModel
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sqlite_polling import open_polling_storage
from tests.application.polling_fixture import (
    LocalFactory,
    LocalSource,
    PollingFixture,
    configuration,
)


class BulkSource(LocalSource):
    async def fetch(self, checkpoint: JsonValue) -> SourceBatch:
        batch = await super().fetch(checkpoint)
        return SourceBatch(
            events=(*batch.events, SourceEvent(
                external_id="second-item", content=TextContent(text="local message"),
            )),
            has_checkpoint=True, checkpoint="next-page",
        )


class BulkFactory(LocalFactory):
    def create(self, config: StrictModel) -> LocalSource:
        source = BulkSource()
        self.sources.append(source)
        return source


class PollingLimitTests(PollingFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sources = BulkFactory()
        self.registry = Registry()
        self.registry.register("sources", "local", self.sources)
        self.registry.register("clients", "fake", self.clients)
        self.parsed = configuration(self.registry)

    async def _poll_batch(self) -> JsonValue:
        async with self.scope() as session:
            await session.repository.commit_batch(BatchCommit(
                "feed", SourceBatch(events=(), has_checkpoint=True, checkpoint="before"),
                self.parsed.snapshot.config_hash, ExternalIdDedup(),
            ))
            running = await self.start(session)
            try:
                await asyncio.wait_for(self.scheduler.jobs[0].operation(), 5)
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)
            return await session.repository.get_checkpoint("feed")

    async def _assert_rejected_batch(self) -> None:
        checkpoint = await self._poll_batch()

        self.assertEqual(checkpoint, "before")
        self.assertEqual(self.sources.sources[0].checkpoints, ["before"])
        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_failed", "mapping")])
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM incoming_events",
            ).fetchone(), (0,))

    async def test_rejects_custom_batch_when_engine_event_bytes_are_lower(self) -> None:
        """Given default storage; When events exceed engine bytes; Then retain prior progress."""
        engine = self.parsed.config.engine.model_copy(update={"max_event_bytes": 1})
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "engine": engine,
        }))

        await self._assert_rejected_batch()

    async def test_rejects_custom_batch_when_engine_batch_count_is_lower(self) -> None:
        """Given default storage; When a batch exceeds engine count; Then retain prior progress."""
        engine = self.parsed.config.engine.model_copy(update={"max_batch_events": 1})
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "engine": engine,
        }))

        await self._assert_rejected_batch()

    async def test_rejects_custom_batch_when_caller_event_bytes_are_even_lower(self) -> None:
        """Given a lower caller byte cap; When polling a batch; Then honor the caller cap."""
        engine = self.parsed.config.engine.model_copy(update={"max_event_bytes": 200})
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "engine": engine,
        }))
        self.settings = replace(self.settings, max_event_bytes=1)

        await self._assert_rejected_batch()

    async def test_rejects_custom_batch_when_caller_batch_count_is_even_lower(self) -> None:
        """Given a lower caller count cap; When polling a custom batch; Then retain that cap."""
        engine = self.parsed.config.engine.model_copy(update={"max_batch_events": 2})
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "engine": engine,
        }))
        self.settings = replace(self.settings, max_batch_events=1)

        await self._assert_rejected_batch()

    async def test_accepts_custom_batch_when_caps_are_default(self) -> None:
        """Given default caps; When polling a valid custom batch; Then persist both events."""
        checkpoint = await self._poll_batch()

        self.assertEqual(checkpoint, "next-page")
        self.assertEqual(self.reports.items, [PollingReport("feed", "poll_ok")])
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM incoming_events",
            ).fetchone(), (2,))

    async def test_preserves_path_and_busy_timeout_when_engine_caps_are_lower(self) -> None:
        """Given explicit DB settings; When lowering engine caps; Then preserve path and timeout."""
        self.settings = replace(self.settings, busy_timeout_ms=2345)
        engine = self.parsed.config.engine.model_copy(update={
            "max_event_bytes": 200, "max_batch_events": 2,
        })
        self.parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "engine": engine,
        }))

        with patch(
            "relay_engine.application.polling.open_polling_storage", wraps=open_polling_storage,
        ) as storage:
            async with self.scope():
                self.assertEqual(storage.call_args.args[0], replace(
                    self.settings, max_event_bytes=200, max_batch_events=2,
                ))

        self.assertTrue(self.path.exists())
