import asyncio
from dataclasses import dataclass
from typing import Never
from unittest.mock import patch

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.models import InboundMessage, JsonContent, SourceEvent
from relay_engine.domain.routing_errors import RoutingError
from tests.application.processor_fixture import BlockingProcessor, FixedFactory, blocking_snapshot
from tests.application.routing_sqlite_fixture import RoutingSqliteFixture
from tests.application.test_routing_session import titled


@dataclass(frozen=True, slots=True)
class BuggyProcessor:
    async def process(self, message: InboundMessage) -> Never:
        raise ValueConstraintError("unexpected plugin defect")


class RoutingWorkerLifecycleTests(RoutingSqliteFixture):
    async def test_propagates_bug_when_processor_raises_an_unexpected_exception(self) -> None:
        # Given a plugin bug that is not a declared routing failure.
        self.registry.register("processors", "block", FixedFactory(BuggyProcessor()))
        await self.ingest((titled("one"),), blocking_snapshot())

        # When an unexpected processor exception escapes routing.
        with self.assertRaises(ValueConstraintError):
            await self.worker.run_once()

        # Then it remains visible and does not charge an attempt or dead-letter the event.
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM dead_letters"), 0)

    async def test_propagates_storage_error_when_recording_a_routing_failure_fails(self) -> None:
        # Given poison work and an unavailable failure-commit boundary.
        await self.ingest_historic((SourceEvent(
            external_id="poison", content=JsonContent(value={}),
        ),))

        # When the failure operation itself cannot commit.
        with (
            patch.object(self.repository, "fail_routing", side_effect=StorageError("busy")),
            self.assertRaises(StorageError),
        ):
            await self.worker.run_once()

        # Then it propagates without an additional failure attempt or DLQ entry.
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM dead_letters"), 0)

    async def test_serializes_scans_when_manual_calls_overlap(self) -> None:
        # Given a processor paused during the first manual scan.
        processor = BlockingProcessor()
        self.registry.register("processors", "block", FixedFactory(processor))
        await self.ingest((titled("one"),), blocking_snapshot())
        async with asyncio.TaskGroup() as tasks:
            first = tasks.create_task(self.worker.run_once())
            await processor.entered.wait()

            # When another scan is requested before the first finishes.
            second = tasks.create_task(self.worker.run_once())
            processor.release.set()

        # Then no event is computed concurrently or twice.
        self.assertEqual((first.result(), second.result()), (1, 0))
        self.assertEqual((processor.calls, processor.peak), (1, 1))

    async def test_leaves_attempt_uncharged_when_routing_is_cancelled(self) -> None:
        # Given one event paused inside its processor.
        processor = BlockingProcessor()
        self.registry.register("processors", "block", FixedFactory(processor))
        await self.ingest((titled("one"),), blocking_snapshot())
        task = asyncio.create_task(self.worker.run_once())
        await processor.entered.wait()

        # When the caller cancels the active scan.
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        # Then cancellation remains recoverable durable pending work.
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 0)
        self.assertEqual(self.scalar("SELECT status FROM incoming_events"), "pending")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM dead_letters"), 0)
        processor.release.set()
        self.assertEqual(await self.worker.run_once(), 1)

    async def test_finishes_current_only_when_stop_is_requested_during_processing(self) -> None:
        # Given ordered events with the first paused inside its processor.
        processor = BlockingProcessor()
        self.registry.register("processors", "block", FixedFactory(processor))
        snapshot = blocking_snapshot()
        await self.ingest((titled("first"),), snapshot)
        self.now += 1
        await self.ingest((titled("later"),), snapshot)
        async with asyncio.TaskGroup() as tasks:
            scan = tasks.create_task(self.worker.run_once())
            await processor.entered.wait()

            # When stopping before releasing the first event.
            self.worker.stop()
            processor.release.set()

        # Then current work commits but later work is not started.
        self.assertEqual(scan.result(), 1)
        self.assertEqual(processor.calls, 1)
        self.assertEqual(self.scalar(
            "SELECT status FROM incoming_events WHERE external_id='later'"
        ), "pending")
        self.assertEqual(await self.worker.run_once(), 0)

    async def test_propagates_storage_error_when_snapshot_read_fails(self) -> None:
        # Given valid work and an unavailable storage read boundary.
        await self.ingest_historic((titled("one"),))

        # When the repository cannot read the snapshot.
        with (
            patch.object(self.repository, "read_snapshot_for_routing",
                         side_effect=StorageError("io")),
            self.assertRaises(StorageError),
        ):
            await self.worker.run_once()

        # Then infrastructure failure never consumes a routing attempt.
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM dead_letters"), 0)

    async def test_propagates_completion_error_when_repository_rejects_commit(self) -> None:
        # Given a successful computation but a failed completion port.
        await self.ingest_historic((titled("one"),))

        # When completion raises even a routing-shaped exception.
        with (
            patch.object(self.repository, "complete_routing",
                         side_effect=RoutingError("processor_failed")),
            self.assertRaises(RoutingError),
        ):
            await self.worker.run_once()

        # Then the worker does not misclassify storage completion as computation failure.
        self.assertEqual(self.scalar("SELECT route_attempts FROM incoming_events"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 0)
