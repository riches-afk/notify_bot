import asyncio
from unittest.mock import patch

from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.inbox import StorageError
from tests.application.polling_fixture import GatedScheduler
from tests.application.streaming_fixture import StreamingFixture
from tests.application.ws_supervisor_fixture import StreamSource, batch


class StreamingFailureTests(StreamingFixture):
    async def test_preserves_startup_error_when_scheduler_close_also_fails(self) -> None:
        """Given startup and cleanup defects; When run starts; Then retain the first object."""
        failure = RuntimeError("startup")
        before = asyncio.all_tasks()

        async def close(scheduler: GatedScheduler) -> None:
            scheduler.closed = True
            raise RuntimeError("cleanup")

        with (patch.object(self.scheduler, "start", side_effect=failure),
              patch.object(GatedScheduler, "aclose", close),
              self.assertRaises(RuntimeError) as raised):
            async with self.scope() as session:
                await asyncio.wait_for(session.run(), 5)

        self.assertIs(raised.exception, failure)
        self.assertEqual(self.stream.checkpoints, [])
        self.assertTrue(self.stream.closed)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_stream_defect_when_adapter_cleanup_also_fails(self) -> None:
        """Given a trusted Source defect; When cleanup fails too; Then retain the Source object."""
        failure = RuntimeError("stream defect")
        self.iterator.steps.append(failure)
        before = asyncio.all_tasks()

        async def close(source: StreamSource) -> None:
            source.closed = True
            raise RuntimeError("cleanup")

        with patch.object(StreamSource, "aclose", close), self.assertRaises(RuntimeError) as raised:
            async with self.scope() as session:
                await asyncio.wait_for(session.run(), 5)

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.iterator.closed)
        self.assertTrue(self.stream.closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_storage_error_when_stream_backlog_read_fails(self) -> None:
        """Given failed shared storage; When a supervisor reads backlog; Then fail the session."""
        failure = StorageError("io")

        async def broken() -> int:
            raise failure

        with self.assertRaises(StorageError) as raised:
            async with self.scope() as session:
                with patch.object(session.repository, "count_backlog", broken):
                    await asyncio.wait_for(session.run(), 5)

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.stream.closed)

    async def test_preserves_reporter_error_when_stream_report_callback_fails(self) -> None:
        """Given a trusted Reporter defect; When a stream commits; Then propagate without retry."""
        failure = LookupError("reporter defect")
        self.iterator.steps.append(batch())

        def broken(report: StreamReport) -> None:
            raise failure

        self.stream_reports.on_emit = broken
        with self.assertRaises(LookupError) as raised:
            async with self.scope() as session:
                await asyncio.wait_for(session.run(), 5)

        self.assertIs(raised.exception, failure)
        self.assertEqual(len(self.stream.checkpoints), 1)
        self.assertTrue(self.iterator.closed)

    async def test_propagates_cleanup_only_error_when_run_stops_normally(self) -> None:
        """Given an adapter cleanup defect; When run otherwise stops; Then propagate that object."""
        failure = RuntimeError("cleanup only")

        async def close(source: StreamSource) -> None:
            source.closed = True
            raise failure

        with patch.object(StreamSource, "aclose", close), self.assertRaises(RuntimeError) as raised:
            async with self.scope() as session:
                running = await self.start(session)
                await asyncio.wait_for(self.iterator.idle.wait(), 5)
                session.stop()
                await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, failure)

    async def test_ignores_handled_caller_when_direct_run_stops_normally(self) -> None:
        """Given handled caller state; When directly awaiting a normal run; Then record no fatal."""
        async with self.scope() as session:
            original = self.scheduler.start

            def start() -> None:
                original()
                asyncio.get_running_loop().call_soon(session.stop)

            with patch.object(self.scheduler, "start", start):
                try:
                    raise LookupError("handled")
                except LookupError:
                    async with asyncio.timeout(5):
                        await session.run()

            self.assertIsNone(session._lifecycle.error)

    async def test_ignores_handled_caller_when_whole_context_exits_normally(self) -> None:
        """Given inherited handled state; When the entire context succeeds; Then do not rethrow."""
        before = asyncio.all_tasks()

        try:
            raise LookupError("handled")
        except LookupError:
            async with self.scope() as session:
                running = await self.start(session)
                session.stop()
                await asyncio.wait_for(running, 5)

        self.assertIsNone(session._lifecycle.error)
        self.assertEqual(asyncio.all_tasks(), before)
