import asyncio
import threading
from unittest.mock import patch

from relay_engine.application.diagnostics import BufferedDiagnostics
from relay_engine.application.source_runner import SourceRunner
from relay_engine.application.ws_supervisor import WebSocketSupervisor
from relay_engine.domain.inbox import DedupPolicy
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.sqlite_inbox import _SqliteInbox
from tests.application.source_runner_fixture import SourceRunnerFixture
from tests.application.ws_supervisor_fixture import WsSupervisorFixture


class PollCommitDiagnosticTests(SourceRunnerFixture):
    async def test_emits_no_commit_ack_when_cancellation_obscures_sqlite_commit(self) -> None:
        """Given queued COMMIT; When cancelled; Then retain uncertainty even if data persists."""
        assert isinstance(self.inbox, _SqliteInbox)
        connection = self.inbox._session._connection
        entered, queued = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        loop = asyncio.get_running_loop()
        original = connection.rollback
        diagnostics = BufferedDiagnostics("run", clock=lambda: self.now)

        def trace(statement: str) -> None:
            if statement.startswith("COMMIT"):
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(10):
                    raise TimeoutError("test commit barrier expired")

        async def rollback() -> None:
            queued.set()
            await original()

        await connection.set_trace_callback(trace)
        runner = SourceRunner(
            self.source, self.repository, self.binding, backlog_soft_limit=10,
            backlog_hard_limit=20, on_committed=lambda: self.notifications.append("committed"),
            reporter=self.reports, diagnostics=diagnostics,
        )

        with patch.object(connection, "rollback", rollback):
            running = asyncio.create_task(runner.run_once())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                requested = diagnostics.drain_records()
                running.cancel()
                await asyncio.wait_for(queued.wait(), 5)
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)

        settled = diagnostics.drain_records()
        self.assertEqual([(record.detail.outcome, record.detail.measurements.item_count)
                          for record in requested if record.detail.stage == "commit"],
                         [("started", 1)])
        self.assertEqual([(record.detail.outcome, record.detail.reason,
                           record.detail.measurements.item_count)
                          for record in settled if record.detail.stage == "commit"],
                         [("unknown", "shutdown", None)])
        self.assertEqual(self.notifications, [])
        self.assertEqual(len(await self.inbox.list_due_events(self.now, 10)), 1)


class StreamCommitDiagnosticTests(WsSupervisorFixture):
    async def test_emits_no_commit_ack_when_cancelled_operation_returns_after_drain(self) -> None:
        """Given durable data with a delayed return; When cancelled; Then never infer an ACK."""
        entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original = self.inbox.commit_batch
        diagnostics = BufferedDiagnostics("run", clock=lambda: self.now)

        async def commit(value: BatchCommit[DedupPolicy]) -> int:
            inserted = await original(value)
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
            return inserted

        supervisor = WebSocketSupervisor(
            self.source, self.inbox, self.binding, backlog_soft_limit=10, backlog_hard_limit=20,
            on_committed=self.notify, reporter=self.reports, jitter=lambda: 1.0, wait=self.wait,
            diagnostics=diagnostics,
        )
        self.supervisors.append(supervisor)

        with patch.object(self.inbox, "commit_batch", commit):
            running = self.start(supervisor)
            try:
                await asyncio.wait_for(entered.wait(), 5)
                requested = diagnostics.drain_records()
                running.cancel()
                await asyncio.wait_for(cancelled.wait(), 5)
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)

        settled = diagnostics.drain_records()
        self.assertEqual([(record.detail.stage, record.detail.outcome) for record in requested
                          if record.detail.stage == "commit"], [("commit", "started")])
        self.assertEqual([(record.detail.outcome, record.detail.reason,
                           record.detail.measurements.item_count)
                          for record in settled if record.detail.stage == "commit"],
                         [("unknown", "shutdown", None)])
        self.assertEqual(self.notifications, [])
        self.assertTrue(self.iterator.closed)
        self.assertEqual(len(await self.inbox.list_due_events(self.now, 10)), 1)
