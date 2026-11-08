import asyncio
from unittest.mock import patch

from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.polling import SourceError
from tests.application.streaming_fixture import StreamingFixture


class StreamingWaitTests(StreamingFixture):
    async def test_stops_backoff_when_network_source_error_is_reported(self) -> None:
        """Given a Source error; When stopping during backoff; Then wake without retry."""
        self.iterator.steps.append(SourceError("request"))
        backoff = asyncio.Event()
        before = asyncio.all_tasks()

        def report(value: StreamReport) -> None:
            if value.code == "reconnect_scheduled":
                backoff.set()

        self.stream_reports.on_emit = report
        async with self.scope() as session:
            running = await self.start(session)
            try:
                await asyncio.wait_for(backoff.wait(), 5)

                session.stop()
                await asyncio.wait_for(running, 5)

                self.assertIsNone(session._lifecycle.error)
                self.assertEqual(len(self.stream.checkpoints), 1)
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)

        self.assertTrue(self.iterator.closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_stops_pressure_wait_when_backlog_prevents_stream_admission(self) -> None:
        """Given hard pressure; When stopping; Then wake without opening a stream."""
        pressured = asyncio.Event()
        before = asyncio.all_tasks()

        async def backlog() -> int:
            return 50_000

        def report(value: StreamReport) -> None:
            if value.code == "backlog_hard":
                pressured.set()

        self.stream_reports.on_emit = report
        async with self.scope() as session:
            with patch.object(session.repository, "count_backlog", backlog):
                running = await self.start(session)
                try:
                    await asyncio.wait_for(pressured.wait(), 5)

                    session.stop()
                    await asyncio.wait_for(running, 5)

                    self.assertEqual(self.stream.checkpoints, [])
                    self.assertIsNone(session._lifecycle.error)
                finally:
                    session.stop()
                    await asyncio.wait_for(running, 5)

        self.assertEqual(asyncio.all_tasks(), before)
