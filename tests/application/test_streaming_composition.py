import asyncio

from relay_engine.application.polling_session import PollingSession
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import ExternalIdDedup
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.repository import BatchCommit
from tests.application.streaming_fixture import StreamingFixture
from tests.application.ws_supervisor_fixture import batch


class StreamingCompositionTests(StreamingFixture):
    async def test_delivers_both_sources_when_mixed_pipeline_runs_explicitly(self) -> None:
        """Given HTTP and streaming batches; When running; Then one pipeline routes both."""
        self.iterator.steps.append(batch("stream-item"))
        before = asyncio.all_tasks()

        async with self.scope() as session:
            self.assertIsInstance(session, PollingSession)
            running = await self.start(session)
            try:
                await self.scheduler.jobs[0].operation()
                client = self.clients.clients[0]
                requests = [await asyncio.wait_for(client.requests.get(), 5) for _ in range(2)]
                await asyncio.wait_for(self.iterator.idle.wait(), 5)
                self.assertEqual(len({request.delivery_id for request in requests}), 2)
                self.assertEqual(self.stream.checkpoints, [None])
                self.assertEqual(self.sources.sources[0].checkpoints, [None])
                self.assertEqual(await session.repository.get_checkpoint("feed"), "next-page")
                self.assertEqual(await session.repository.get_checkpoint("live"), None)
                self.assertEqual(len(session._supervisors), 1)
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)

        self.assertTrue(self.iterator.closed)
        self.assertTrue(self.stream.closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_generic_checkpoint_when_stream_has_no_replay_policy(self) -> None:
        """Given old generic progress; When a nonreplay stream commits; Then do not infer replay."""
        self.iterator.steps.append(batch())
        async with self.scope() as session:
            await session.repository.commit_batch(BatchCommit(
                "live", SourceBatch(events=(), has_checkpoint=True, checkpoint="generic-seed"),
                self.parsed.snapshot.config_hash, ExternalIdDedup(),
            ))

            running = await self.start(session)
            try:
                await asyncio.wait_for(self.iterator.idle.wait(), 5)
                self.assertEqual(await session.repository.get_checkpoint("live"), "generic-seed")
                self.assertEqual(session._supervisors[0]._binding.policy.replay, "none")
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)

    async def test_rejects_later_runs_when_session_overlaps_or_has_stopped(self) -> None:
        """Given an invoked mixed session; When invoking again; Then reject overlap and restart."""
        async with self.scope() as session:
            running = await self.start(session)
            try:
                with self.assertRaises(ValueConstraintError):
                    await session.run()
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)
            with self.assertRaises(ValueConstraintError):
                await session.run()

    async def test_rejects_first_run_when_session_was_stopped_at_entry(self) -> None:
        """Given an entered session; When stopped before run; Then never start stream jobs."""
        async with self.scope() as session:
            session.stop()

            with self.assertRaises(ValueConstraintError):
                await session.run()

            self.assertEqual(self.stream.checkpoints, [])
            self.assertFalse(self.scheduler.started.is_set())
