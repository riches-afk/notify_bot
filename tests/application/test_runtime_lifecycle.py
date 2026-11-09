import asyncio
from unittest.mock import patch

from relay_engine.application.observed_deliveries import ObservedDeliveryRepository
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner, read_runtime_snapshot
from relay_engine.infrastructure.sqlite_inbox import open_inbox
from tests.application.polling_fixture import GatedScheduler
from tests.application.runtime_fixture import RuntimeFixture


class RuntimeLifecycleTests(RuntimeFixture):
    async def test_runs_continuously_when_configuration_is_valid(self) -> None:
        """Given validated configuration; When started; Then own the actual session until stop."""
        before = asyncio.all_tasks()
        running = await self.start_runtime()
        try:
            self.assertFalse(running.done())
            self.assertIs(self.received, self.parsed)
            self.assertIsNotNone(self.session)
            assert self.session is not None
            self.assertEqual(self.session.observation.phase, "running")
            assert self.received_settings is not None
            self.assertEqual(self.received_settings.database, self.path)
            self.assertEqual(self.received_settings.busy_timeout_ms, 1234)
            self.check.assert_called_once_with(self.config_path)
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)
        snapshot = await read_runtime_snapshot(self.path)
        assert snapshot is not None
        self.assertEqual(snapshot.phase, "stopped")
        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_does_not_start_when_stop_is_latched_before_run(self) -> None:
        """Given pre-start stop; When run; Then consume the invocation without opening resources."""
        self.runtime.stop()

        await self.runtime.run()

        self.check.assert_not_called()
        self.assertFalse(self.path.exists())
        self.assertFalse(self.entered.is_set())
        with self.assertRaises(ValueConstraintError):
            await self.runtime.run()

    async def test_skips_work_when_stop_occurs_during_session_entry(self) -> None:
        """Given held entry; When stopped before entry returns; Then close without recovery."""
        self.entry_release.clear()
        running = asyncio.create_task(self.runtime.run())
        await asyncio.wait_for(self.entered.wait(), 5)

        self.runtime.stop()
        self.entry_release.set()
        await asyncio.wait_for(running, 5)

        self.assertFalse(self.scheduler.started.is_set())
        self.assertEqual(self.sources.sources[0].checkpoints, [])
        self.assertTrue(self.sources.sources[0].closed)

    async def test_rejects_overlap_and_restart_when_runtime_is_one_shot(self) -> None:
        """Given a running invocation; When called again or after stop; Then reject both."""
        running = await self.start_runtime()
        try:
            with self.assertRaises(ValueConstraintError):
                await self.runtime.run()
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)
        with self.assertRaises(ValueConstraintError):
            await self.runtime.run()

    async def test_holds_owner_when_repeated_cancellation_meets_physical_tail(self) -> None:
        """Given held cleanup; When repeatedly cancelled; Then retain ownership until drained."""
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.scheduler.aclose

        async def close(scheduler: GatedScheduler) -> None:
            entered.set()
            await release.wait()
            await original()

        with patch.object(GatedScheduler, "aclose", close):
            running = await self.start_runtime()
            running.cancel()
            await asyncio.wait_for(entered.wait(), 5)
            try:
                running.cancel()
                self.runtime.stop()
                with self.assertRaises(RuntimeStateError):
                    async with open_runtime_owner(self.path):
                        self.fail("owner released before physical drain")
                self.assertFalse(running.done())
                self.assertFalse(self.sources.sources[0].closed)
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, 5)
        async with open_runtime_owner(self.path):
            self.assertTrue(self.sources.sources[0].closed)

    async def test_skips_workers_when_stop_is_latched_during_recovery(self) -> None:
        """Given held recovery; When stopped; Then drain it without starting workers."""
        entered, release = asyncio.Event(), asyncio.Event()
        original = ObservedDeliveryRepository.recover_expired_claims

        async def recover(
            repository: ObservedDeliveryRepository, now_ms: int, *, limit: int = 1000,
            excluded_delivery_ids: tuple[str, ...] = (),
        ) -> int:
            entered.set()
            await release.wait()
            return await original(repository, now_ms, limit=limit,
                                  excluded_delivery_ids=excluded_delivery_ids)

        with patch.object(ObservedDeliveryRepository, "recover_expired_claims", recover):
            running = asyncio.create_task(self.runtime.run())
            await asyncio.wait_for(entered.wait(), 5)
            self.runtime.stop()
            self.runtime.stop()
            release.set()
            await asyncio.wait_for(running, 5)

        self.assertFalse(self.scheduler.started.is_set())
        self.assertEqual(self.sources.sources[0].checkpoints, [])

    async def test_publishes_starting_when_existing_database_precedes_held_entry(self) -> None:
        """Given existing SQLite and held entry; When starting; Then expose this run as starting."""
        async with open_inbox(self.settings) as repository:
            await repository.persist_snapshot(self.parsed.snapshot)
        self.entry_release.clear()
        running = asyncio.create_task(self.runtime.run())
        try:
            await asyncio.wait_for(self.entered.wait(), 5)

            snapshot = await read_runtime_snapshot(self.path)

            assert snapshot is not None
            self.assertEqual(snapshot.phase, "starting")
            self.assertEqual(snapshot.config_hash, self.parsed.snapshot.config_hash)
        finally:
            self.runtime.stop()
            self.entry_release.set()
            await asyncio.wait_for(running, 5)
