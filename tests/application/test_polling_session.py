import asyncio

from relay_engine.application.polling import open_polling
from relay_engine.domain.errors import ValueConstraintError
from tests.application.polling_fixture import GatedScheduler, PollingFixture


class PollingSessionTests(PollingFixture):
    async def test_stays_inert_when_context_is_entered(self) -> None:
        """Given valid local adapters; When entering; Then no tasks, fetches or sends start."""
        before = asyncio.all_tasks()

        async with open_polling(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
            registry=self.registry, scheduler_factory=lambda: self.scheduler,
        ) as session:
            self.assertEqual(asyncio.all_tasks(), before)
            self.assertEqual(self.sources.sources[0].checkpoints, [])
            self.assertEqual(self.clients.clients[0].sent, [])
            self.assertFalse(self.scheduler.started.is_set())
            self.assertIsNotNone(await session.repository.load_snapshot(
                self.parsed.snapshot.config_hash,
            ))

        self.assertTrue(self.sources.sources[0].closed)
        self.assertTrue(self.clients.clients[0].closed)

    async def test_deduplicates_when_continuous_pipeline_restarts(self) -> None:
        """Given a real SQLite pipeline; When replaying after reopen; Then send only once."""
        for cycle in range(2):
            scheduler = GatedScheduler()
            async with open_polling(
                self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
                registry=self.registry, scheduler_factory=scheduler.factory,
            ) as session:
                running = asyncio.create_task(session.run())
                try:
                    await asyncio.wait_for(scheduler.started.wait(), 5)
                    await asyncio.wait_for(scheduler.jobs[0].operation(), 5)
                    if cycle == 0:
                        await asyncio.wait_for(self.clients.clients[-1].requests.get(), 5)
                    session.stop()
                    await asyncio.wait_for(running, 5)
                finally:
                    await session.aclose()
                    await asyncio.gather(running, return_exceptions=True)
                self.assertEqual(await session.repository.get_checkpoint("feed"), "next-page")

        self.assertEqual([len(client.sent) for client in self.clients.clients], [1, 0])
        self.assertEqual([source.checkpoints for source in self.sources.sources],
                         [[None], ["next-page"]])

    async def test_rejects_invocations_when_running_or_stopped(self) -> None:
        """Given a started session; When overlapping or restarting; Then reject both calls."""
        async with open_polling(
            self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
            registry=self.registry, scheduler_factory=lambda: self.scheduler,
        ) as session:
            running = asyncio.create_task(session.run())
            await asyncio.wait_for(self.scheduler.started.wait(), 5)
            try:
                with self.assertRaises(ValueConstraintError):
                    await session.run()
            finally:
                session.stop()
                await asyncio.wait_for(running, 5)
            with self.assertRaises(ValueConstraintError):
                await session.run()
