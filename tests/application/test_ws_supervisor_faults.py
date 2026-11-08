import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.domain.streaming import StreamPolicy
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.application.source_runner_fixture import turn
from tests.application.ws_supervisor_fixture import StreamIterator, WsSupervisorFixture, batch


class WsSupervisorFaultTests(WsSupervisorFixture):
    async def test_preserves_backlog_fault_when_storage_fails_before_connect(self) -> None:
        """Given a failed backlog read; When running; Then propagate storage identity."""
        error = StorageError("busy")

        async def fail() -> int:
            raise error

        with (
            patch.object(self.inbox, "count_backlog", fail),
            self.assertRaises(StorageError) as raised,
        ):
            await self.supervisor().run()

        self.assertIs(raised.exception, error)
        self.assertEqual(self.source.opened, [])
        self.assertEqual(self.wait.delays, [])

    async def test_preserves_checkpoint_fault_when_storage_fails_before_connect(self) -> None:
        """Given a failed checkpoint read; When running; Then propagate storage identity."""
        error = StorageError("corrupt")

        async def fail(source_id: str) -> JsonValue:
            raise error

        with (
            patch.object(self.inbox, "get_checkpoint", fail),
            self.assertRaises(StorageError) as raised,
        ):
            await self.supervisor().run()

        self.assertIs(raised.exception, error)
        self.assertEqual(self.source.opened, [])

    async def test_propagates_reporter_bug_when_it_uses_an_expected_source_error_type(self) -> None:
        """Given a reporter defect; When reporting success; Then never retry as SourceError."""
        error = SourceError("request")
        self.iterator.close_error = RuntimeError("secondary cleanup defect")

        def fail(report: StreamReport) -> None:
            raise error

        self.reports.on_emit = fail

        with self.assertRaises(SourceError) as raised:
            await self.supervisor().run()

        self.assertIs(raised.exception, error)
        self.assertTrue(self.iterator.closed)
        self.assertEqual(self.wait.delays, [])
        self.assertEqual(len(await self.inbox.list_due_events(self.now, 10)), 1)

    async def test_retries_connect_failure_when_source_stream_raises_expected_error(self) -> None:
        """Given a synchronous connect failure; When starting; Then report safe failure."""
        def fail(checkpoint: JsonValue) -> StreamIterator:
            raise SourceError("request")

        with patch.object(self.source, "stream", fail):
            supervisor = self.supervisor()
            running = self.start(supervisor)

            await asyncio.wait_for(self.wait.entered.wait(), 5)
            supervisor.stop()
            await asyncio.wait_for(running, 5)

        self.assertEqual(self.reports.items[:2], [
            StreamReport("feed", "stream_failed", "request"),
            StreamReport("feed", "gap_risk", "disconnect"),
        ])

    async def test_reports_cleanup_source_failure_when_transport_close_is_expected(self) -> None:
        """Given an expected transport close failure; When EOF closes; Then report and back off."""
        self.iterator.steps = [StopAsyncIteration()]
        self.iterator.close_error = SourceError("request")
        supervisor = self.supervisor()
        running = self.start(supervisor)

        await asyncio.wait_for(self.wait.entered.wait(), 5)
        supervisor.stop()
        await asyncio.wait_for(running, 5)

        self.assertEqual(self.reports.items[0], StreamReport("feed", "stream_failed", "request"))
        self.assertEqual(self.iterator.close_calls, 1)

    async def test_rejects_event_atomically_when_storage_event_cap_is_lower(self) -> None:
        """Given a lower event cap; When storage rejects ingestion; Then retain progress."""
        await self.seed_checkpoint("before")
        repository = await self.stack.enter_async_context(open_routing_inbox(
            SqliteSettings(self.path, max_event_bytes=1), retry_policy=RoutingRetryPolicy(),
        ))
        self.iterator.steps = [batch(checkpoint="after")]
        binding = replace(self.binding, policy=StreamPolicy("checkpoint"))
        with patch.object(self.inbox, "commit_batch", repository.commit_batch):
            supervisor = self.supervisor(binding=binding)
            running = self.start(supervisor)

            await asyncio.wait_for(self.wait.entered.wait(), 5)
            supervisor.stop()
            await asyncio.wait_for(running, 5)

        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(await self.inbox.list_due_events(self.now, 10), ())
        self.assertEqual(self.notifications, [])

    async def test_preserves_fatal_identity_when_cancelled_during_failing_cleanup(self) -> None:
        """Given fatal and cleanup faults; When cancellation follows; Then keep first fatal."""
        primary = RuntimeError("first defect")
        self.iterator.steps = [primary]
        self.iterator.close_error = RuntimeError("secondary defect")
        self.iterator.close_release.clear()
        supervisor = self.supervisor()
        before = asyncio.all_tasks()
        running = self.start(supervisor)
        await asyncio.wait_for(self.iterator.close_entered.wait(), 5)

        running.cancel()
        await turn()
        self.assertFalse(running.done())
        self.iterator.close_release.set()
        with self.assertRaises(RuntimeError) as raised:
            await running

        self.assertIs(raised.exception, primary)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_cancellation_when_cleanup_also_has_a_defect(self) -> None:
        """Given an idle Source and close defect; When cancelled; Then retain cancellation."""
        self.iterator.steps = []
        self.iterator.close_error = RuntimeError("cleanup defect")
        supervisor = self.supervisor()
        running = self.start(supervisor)
        await asyncio.wait_for(self.iterator.idle.wait(), 5)

        running.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await running

        self.assertTrue(self.iterator.closed)
        self.assertEqual(self.wait.delays, [])
