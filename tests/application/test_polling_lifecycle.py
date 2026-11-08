import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.routing_worker import RoutingWorker
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polling import SchedulerError
from tests.application.polling_fixture import PollingFixture, turn


class PollingLifecycleTests(PollingFixture):
    async def test_drains_explicit_run_when_context_exits_while_active(self) -> None:
        """Given an active run; When leaving its context; Then finish it before adapters close."""
        before = asyncio.all_tasks()
        async with self.scope() as session:
            running = await self.start(session)

        self.assertTrue(running.done())
        self.assertIsNone(running.result())
        self.assertEqual(asyncio.all_tasks(), before)
        self.assertTrue(self.clients.clients[0].closed)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertEqual(self.scheduler.close_calls, 1)

    async def test_starts_nothing_when_stop_precedes_queued_callback(self) -> None:
        """Given a registered callback; When invoked after stop; Then admit no Source operation."""
        async with self.scope() as session:
            running = await self.start(session)
            session.stop()

            await self.scheduler.jobs[0].operation()
            await asyncio.wait_for(running, 5)

            self.assertEqual(self.sources.sources[0].checkpoints, [])

    async def test_closes_inert_session_when_cancel_precedes_run_entry(self) -> None:
        """Given a queued run; When cancelled before entry; Then close an inert session."""
        before = asyncio.all_tasks()
        async with self.scope() as session:
            running = asyncio.create_task(session.run())
            running.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await running

        self.assertFalse(self.scheduler.started.is_set())
        self.assertEqual(asyncio.all_tasks(), before)
        self.assertTrue(self.sources.sources[0].closed)

    async def test_preserves_identity_when_source_bug_stops_every_component(self) -> None:
        """Given an unexpected Source bug; When a poll runs; Then drain and raise that object."""
        failure = RuntimeError("private-source-defect")
        before = asyncio.all_tasks()
        with self.assertRaises(RuntimeError) as raised:
            async with self.scope() as session:
                self.sources.sources[0].error = failure
                running = await self.start(session)
                await self.scheduler.jobs[0].operation()

                await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.scheduler.paused.is_set())
        self.assertTrue(self.clients.clients[0].closed)
        self.assertTrue(self.sources.sources[0].closed)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_reports_safely_when_scheduler_fails(self) -> None:
        """Given a native failure signal; When it fires; Then report a fixed code and stop."""
        with self.assertRaises(SchedulerError) as raised:
            async with self.scope() as session:
                running = await self.start(session)

                self.scheduler.failure.set()
                await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, self.scheduler.error)
        self.assertEqual([(report.source_id, report.code, report.reason)
                          for report in self.reports.items], [(None, "scheduler_failed", None)])
        self.assertTrue(self.sources.sources[0].closed)

    async def test_propagates_worker_defect_when_router_exits(self) -> None:
        """Given a routing worker defect; When its task fails; Then stop polling coherently."""
        failure = RuntimeError("private-router-defect")

        async def broken(worker: RoutingWorker, limit: int = 50) -> int:
            raise failure

        with (
            patch.object(RoutingWorker, "run_once", broken),
            self.assertRaises(RuntimeError) as raised,
        ):
            async with self.scope() as session:
                running = asyncio.create_task(session.run())

                await asyncio.wait_for(running, 5)

        self.assertIs(raised.exception, failure)
        self.assertTrue(self.scheduler.closed)

    async def test_rejects_restart_when_session_is_stopped_before_run(self) -> None:
        """Given an inert session; When stopped before run; Then prohibit future admission."""
        async with self.scope() as session:
            session.stop()

            with self.assertRaises(ValueConstraintError):
                await session.run()

        self.assertFalse(self.scheduler.started.is_set())

    async def test_preserves_cancellation_when_run_is_cancelled_repeatedly(self) -> None:
        """Given a held Source; When run and close are cancelled; Then retain physical ownership."""
        before = asyncio.all_tasks()
        parsed = replace(self.parsed, config=self.parsed.config.model_copy(update={
            "engine": self.parsed.config.engine.model_copy(update={"shutdown_grace_seconds": 17}),
        }))
        self.parsed = parsed
        deadline = asyncio.Event()
        grace_entered = asyncio.Event()
        budgets: list[float] = []
        original_wait = asyncio.wait

        async def grace(
            pending: set[asyncio.Future[None]], **options: float,
        ) -> tuple[set[asyncio.Future[None]], set[asyncio.Future[None]]]:
            budgets.append(options["timeout"])
            grace_entered.set()
            await deadline.wait()
            return await original_wait(pending, timeout=0)

        with patch("relay_engine.application.polling_lifecycle.wait", grace):
            async with self.scope() as session:
                source = self.sources.sources[0]
                source.release.clear()
                running = await self.start(session)
                callback = asyncio.create_task(self.scheduler.jobs[0].operation())
                closing: asyncio.Task[None] | None = None
                try:
                    await asyncio.wait_for(source.entered.wait(), 5)
                    running.cancel()
                    await asyncio.wait_for(grace_entered.wait(), 5)
                    closing = asyncio.create_task(session.aclose())
                    deadline.set()
                    await asyncio.wait_for(source.cancelled.wait(), 5)
                    for _ in range(3):
                        running.cancel()
                        closing.cancel()
                        await turn()
                        self.assertFalse(running.done())
                        self.assertFalse(closing.done())
                        self.assertFalse(source.closed)
                        self.assertFalse(self.clients.clients[0].closed)
                        self.assertIsNotNone(await session.repository.load_snapshot(
                            self.parsed.snapshot.config_hash,
                        ))
                finally:
                    deadline.set()
                    source.release.set()
                    await asyncio.gather(callback, return_exceptions=True)
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(running, 5)
                    if closing is not None:
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(closing, 5)

        self.assertEqual(len(budgets), 1)
        self.assertGreater(budgets[0], 0)
        self.assertLessEqual(budgets[0], 17)
        self.assertEqual(asyncio.all_tasks(), before)
