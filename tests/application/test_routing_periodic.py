import asyncio

from tests.application.processor_fixture import BlockingProcessor, FixedFactory, blocking_snapshot
from tests.application.routing_sqlite_fixture import RoutingSqliteFixture
from tests.application.test_routing_session import titled


class ControlledWait:
    def __init__(self) -> None:
        self.entered: asyncio.Queue[bool] = asyncio.Queue()
        self.ticks: asyncio.Queue[None] = asyncio.Queue()

    async def __call__(self, wake: asyncio.Event) -> None:
        self.entered.put_nowait(wake.is_set())
        await self.ticks.get()


class RoutingPeriodicTests(RoutingSqliteFixture):
    async def test_scans_without_notifications_when_periodic_wait_completes(self) -> None:
        # Given a running empty inbox with a deterministic periodic wait seam.
        wait = ControlledWait()
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.worker.run(wait=wait))
            await wait.entered.get()
            await self.ingest_historic((titled("later"),))

            # When a scan interval expires without any notify signal.
            wait.ticks.put_nowait(None)
            await wait.entered.get()

            # Then durable work is recovered without an in-memory event queue.
            self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 1)
            self.worker.stop()
            wait.ticks.put_nowait(None)

    async def test_preserves_wake_when_notification_arrives_during_scan(self) -> None:
        # Given a periodic scan paused in its first processor.
        processor = BlockingProcessor()
        self.registry.register("processors", "block", FixedFactory(processor))
        snapshot = blocking_snapshot()
        await self.ingest((titled("first"),), snapshot)
        observed: asyncio.Queue[bool] = asyncio.Queue()

        async def wait(wake: asyncio.Event) -> None:
            observed.put_nowait(wake.is_set())
            await wake.wait()

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.worker.run(wait=wait))
            await processor.entered.wait()
            self.now += 1
            await self.ingest((titled("later"),), snapshot)

            # When work arrives and wakes the worker before its current scan finishes.
            self.worker.notify()
            processor.release.set()

            # Then the wake survives and accelerates a second durable scan.
            self.assertTrue(await observed.get())
            self.assertFalse(await observed.get())
            self.assertEqual(self.scalar("SELECT COUNT(*) FROM deliveries"), 2)
            self.worker.stop()

    async def test_exits_idle_run_when_stop_wakes_periodic_wait(self) -> None:
        # Given an idle worker waiting for either notification or its interval.
        waiting = asyncio.Event()

        async def wait(wake: asyncio.Event) -> None:
            waiting.set()
            await wake.wait()

        async with asyncio.TaskGroup() as tasks:
            task = tasks.create_task(self.worker.run(wait=wait))
            await waiting.wait()

            # When stop is requested without new inbox work.
            self.worker.stop()

        # Then the run loop exits cleanly without background tasks.
        self.assertIsNone(task.result())
