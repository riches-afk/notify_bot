import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from unittest.mock import patch

from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.inbox import DedupPolicy, StorageError
from relay_engine.domain.models import JsonValue, SourceBatch
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.domain.streaming import StreamPolicy
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_routing import open_routing_inbox
from tests.application.ws_supervisor_fixture import WsSupervisorFixture, batch


class UnclosableIterator:
    def __init__(self) -> None:
        self.advanced = False

    def __aiter__(self) -> "UnclosableIterator":
        return self

    async def __anext__(self) -> SourceBatch:
        self.advanced = True
        raise StopAsyncIteration


class WsSupervisorErrorTests(WsSupervisorFixture):
    async def test_rejects_before_advance_when_iterator_has_no_explicit_close(self) -> None:
        """Given an unclosable iterator; When starting an attempt; Then fail before advancing."""
        iterator = UnclosableIterator()

        def stream(checkpoint: JsonValue) -> AsyncIterator[SourceBatch]:
            return iterator

        with (
            patch.object(self.source, "stream", stream),
            self.assertRaises(ConfigurationError) as raised,
        ):
            await self.supervisor().run()

        self.assertFalse(iterator.advanced)
        self.assertNotIn("feed", str(raised.exception))
        self.assertEqual(self.notifications, [])

    async def test_rejects_checkpoint_when_source_declares_no_replay(self) -> None:
        """Given nonreplay policy; When a batch claims even null progress; Then reject unchanged."""
        self.iterator.steps = [SourceBatch(events=(), has_checkpoint=True, checkpoint=None)]
        await self.seed_checkpoint("before")

        with self.assertRaises(ConfigurationError):
            await self.supervisor().run()

        self.assertEqual(await self.inbox.get_checkpoint("feed"), "before")
        self.assertEqual(self.notifications, [])
        self.assertTrue(self.iterator.closed)

    async def test_retries_from_durable_progress_when_storage_cap_rejects_batch(self) -> None:
        """Given a lower storage cap; When batch ingestion rejects; Then keep progress atomic."""
        await self.seed_checkpoint("before")
        repository = await self.stack.enter_async_context(open_routing_inbox(
            SqliteSettings(self.path, max_batch_events=1), retry_policy=RoutingRetryPolicy(),
        ))
        self.iterator.steps = [SourceBatch(events=batch("first").events + batch("second").events,
                                           has_checkpoint=True, checkpoint="after")]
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
        self.assertEqual([(report.code, report.reason) for report in self.reports.items
                          if report.code == "stream_failed"], [("stream_failed", "mapping")])

    async def test_preserves_first_error_when_plugin_and_cleanup_both_fail(self) -> None:
        """Given plugin and close defects; When unwinding; Then preserve first identity."""
        primary = RuntimeError("plugin defect")
        self.iterator.steps = [primary]
        self.iterator.close_error = RuntimeError("cleanup defect")

        with self.assertRaises(RuntimeError) as raised:
            await self.supervisor().run()

        self.assertIs(raised.exception, primary)
        self.assertEqual(self.iterator.close_calls, 1)
        self.assertEqual(self.wait.delays, [])

    async def test_preserves_storage_error_when_cleanup_also_fails(self) -> None:
        """Given storage and close faults; When committing; Then preserve the storage object."""
        primary = StorageError("full")
        self.iterator.close_error = RuntimeError("cleanup defect")

        async def fail(commit: BatchCommit[DedupPolicy]) -> int:
            raise primary

        with (
            patch.object(self.inbox, "commit_batch", fail),
            self.assertRaises(StorageError) as raised,
        ):
            await self.supervisor().run()

        self.assertIs(raised.exception, primary)
        self.assertEqual(self.notifications, [])
        self.assertEqual(self.wait.delays, [])

    async def test_propagates_cleanup_only_bug_when_stream_stops_normally(self) -> None:
        """Given a normal batch and close defect; When stopped; Then cleanup alone is fatal."""
        error = RuntimeError("cleanup defect")
        self.iterator.close_error = error
        supervisor = self.supervisor()
        self.stop_after_result(supervisor)

        with self.assertRaises(RuntimeError) as raised:
            await supervisor.run()

        self.assertIs(raised.exception, error)

    async def test_keeps_normal_exit_clean_when_caller_has_handled_an_exception(self) -> None:
        """Given handled caller state; When awaiting normal stop; Then do not register it."""
        supervisor = self.supervisor()
        self.stop_after_result(supervisor)

        try:
            raise RuntimeError("already handled caller error")
        except RuntimeError:
            await supervisor.run()

        self.assertTrue(self.iterator.closed)
        self.assertEqual(self.notifications, ["committed"])

    async def test_propagates_cleanup_only_bug_when_caller_error_is_already_handled(self) -> None:
        """Given handled caller state and close failure; When stopping; Then raise cleanup."""
        error = RuntimeError("cleanup defect")
        self.iterator.close_error = error
        supervisor = self.supervisor()
        self.stop_after_result(supervisor)

        try:
            raise RuntimeError("already handled caller error")
        except RuntimeError:
            with self.assertRaises(RuntimeError) as raised:
                await supervisor.run()

        self.assertIs(raised.exception, error)

    async def test_propagates_plugin_bug_when_advance_raises_value_constraint(self) -> None:
        """Given a plugin defect; When advancing; Then do not classify as ingestion rejection."""
        error = ValueConstraintError("plugin defect")

        async def advance() -> SourceBatch:
            raise error

        with (
            patch.object(self.iterator, "__anext__", advance),
            self.assertRaises(ValueConstraintError) as raised,
        ):
            await self.supervisor().run()

        self.assertIs(raised.exception, error)
        self.assertEqual(self.wait.delays, [])
