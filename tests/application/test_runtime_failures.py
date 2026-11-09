import asyncio
from unittest.mock import patch

from relay_engine.application.polling_session import PollingSession
from relay_engine.application.runtime_monitoring import RuntimeMonitor
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import FileIdentity, RuntimeSnapshot, RuntimeStateError
from relay_engine.infrastructure.json_logging import JsonLogWriter
from relay_engine.infrastructure.runtime_sidecar import Publisher, read_runtime_snapshot
from tests.application.dispatcher_fixture import DispatchClient
from tests.application.polling_fixture import GatedScheduler
from tests.application.runtime_clock_fixture import ManualClock
from tests.application.runtime_fixture import RuntimeFixture


class FalsyFailure(RuntimeError):
    def __bool__(self) -> bool:
        return False


class RuntimeFailureTests(RuntimeFixture):
    async def test_publishes_failed_before_drain_when_startup_fatal_is_falsy(self) -> None:
        """Given falsy startup failure; When cleanup is held; Then expose failed before drain."""
        failure = FalsyFailure("private-startup-detail")
        entered, release = asyncio.Event(), asyncio.Event()
        clock = ManualClock()
        self.runtime._settings = clock.settings()

        async def close(scheduler: GatedScheduler) -> None:
            entered.set()
            await release.wait()
            raise LookupError("later cleanup")

        with (patch.object(self.scheduler, "start", side_effect=failure),
              patch.object(GatedScheduler, "aclose", close)):
            running = asyncio.create_task(self.runtime.run())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                interval = await asyncio.wait_for(clock.heartbeats.get(), 5)
                clock.advance(interval)
                await asyncio.wait_for(clock.heartbeats.get(), 5)
                snapshot = await read_runtime_snapshot(self.path)
                assert snapshot is not None
                self.assertEqual(snapshot.phase, "failed")
                self.assertFalse(running.done())
                self.assertNotIn("private-startup-detail", self.log.getvalue())
            finally:
                release.set()
                with self.assertRaises(FalsyFailure) as raised:
                    await asyncio.wait_for(running, 5)
            self.assertIs(raised.exception, failure)

    async def test_preserves_logger_bug_when_later_cleanup_fails(self) -> None:
        """Given a writer bug; When pipeline cleanup also fails; Then retain the writer object."""
        failure = FalsyFailure("writer")

        async def close(scheduler: GatedScheduler) -> None:
            raise LookupError("later")

        with (patch.object(JsonLogWriter, "publish", side_effect=failure),
              patch.object(GatedScheduler, "aclose", close),
              self.assertRaises(FalsyFailure) as raised):
            await self.runtime.run()

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)

    async def test_stops_pipeline_when_monitor_fails(self) -> None:
        """Given a monitor bug; When its task fails; Then stop and drain the actual pipeline."""
        failure = FalsyFailure("monitor")
        before = asyncio.all_tasks()
        with (patch.object(RuntimeMonitor, "run", side_effect=failure),
              self.assertRaises(FalsyFailure) as raised):
            await asyncio.wait_for(self.runtime.run(), 5)

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.scheduler.closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_rejects_unexpected_exit_when_session_returns_without_stop(self) -> None:
        """Given a session returning normally; When no stop was requested; Then fail the daemon."""
        with (patch.object(PollingSession, "run", return_value=None),
              self.assertRaises(ValueConstraintError)):
            await asyncio.wait_for(self.runtime.run(), 5)

    async def test_ignores_handled_caller_when_runtime_stops_normally(self) -> None:
        """Given inherited handled error; When the daemon stops normally; Then adopt no error."""
        original = self.scheduler.start

        def start() -> None:
            original()
            asyncio.get_running_loop().call_soon(self.runtime.stop)

        with patch.object(self.scheduler, "start", start):
            try:
                raise LookupError("handled caller")
            except LookupError:
                await asyncio.wait_for(self.runtime.run(), 5)

        snapshot = await read_runtime_snapshot(self.path)
        assert snapshot is not None
        self.assertEqual(snapshot.phase, "stopped")

    async def test_preserves_session_error_when_monitor_fails_before_next_sample(self) -> None:
        """Given an unsampled session fatal; When monitoring fails later; Then keep the session."""
        first = FalsyFailure("first session")
        entered, release = asyncio.Event(), asyncio.Event()

        async def close(scheduler: GatedScheduler) -> None:
            entered.set()
            await release.wait()

        async def monitor(
            owner: RuntimeMonitor, session: PollingSession,
            database: FileIdentity, writer: JsonLogWriter,
        ) -> None:
            await entered.wait()
            raise LookupError("later monitor")

        with (patch.object(self.scheduler, "start", side_effect=first),
              patch.object(GatedScheduler, "aclose", close),
              patch.object(RuntimeMonitor, "run", monitor)):
            running = asyncio.create_task(self.runtime.run())
            await asyncio.wait_for(entered.wait(), 5)
            try:
                await asyncio.wait_for(self.runtime._stopped.wait(), 5)
            finally:
                release.set()
                with self.assertRaises(FalsyFailure) as raised:
                    await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, first)

    async def test_stops_and_finalizes_failed_when_sidecar_publication_fails(self) -> None:
        """Given failed publication; When monitoring runs; Then stop work and finalize failed."""
        failure = RuntimeStateError("publication")
        original = Publisher.publish
        publications = 0

        async def publish(publisher: Publisher, snapshot: RuntimeSnapshot) -> None:
            nonlocal publications
            publications += 1
            if publications == 2:
                raise failure
            await original(publisher, snapshot)

        with (patch.object(Publisher, "publish", publish),
              self.assertRaises(RuntimeStateError) as raised):
            await asyncio.wait_for(self.runtime.run(), 5)

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.sources.sources[0].closed)
        snapshot = await read_runtime_snapshot(self.path)
        assert snapshot is not None
        self.assertEqual(snapshot.phase, "failed")

    async def test_raises_cleanup_error_when_caller_exception_is_already_handled(self) -> None:
        """Given handled caller state; When only cleanup fails; Then raise its owned error."""
        failure = FalsyFailure("owned cleanup")
        original = self.scheduler.start

        def start() -> None:
            original()
            asyncio.get_running_loop().call_soon(self.runtime.stop)

        async def close(scheduler: GatedScheduler) -> None:
            raise failure

        with (patch.object(self.scheduler, "start", start),
              patch.object(GatedScheduler, "aclose", close),
              self.assertRaises(FalsyFailure) as raised):
            try:
                raise LookupError("handled caller")
            except LookupError:
                await asyncio.wait_for(self.runtime.run(), 5)

        self.assertIs(raised.exception, failure)

    async def test_publishes_no_snapshot_when_preflight_fails_before_database_exists(self) -> None:
        """Given failing preflight and no DB; When startup fails; Then fabricate no DB identity."""
        failure = FalsyFailure("preflight")
        with (patch.object(DispatchClient, "validate_destination", side_effect=failure),
              self.assertRaises(FalsyFailure) as raised):
            await asyncio.wait_for(self.runtime.run(), 5)

        self.assertIs(raised.exception, failure)
        self.assertFalse(self.path.exists())
        self.assertIsNone(await read_runtime_snapshot(self.path))
