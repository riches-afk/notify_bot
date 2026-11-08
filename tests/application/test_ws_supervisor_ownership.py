import asyncio

from relay_engine.domain.errors import ValueConstraintError
from tests.application.source_runner_fixture import turn
from tests.application.ws_supervisor_fixture import WsSupervisorFixture


class WsSupervisorOwnershipTests(WsSupervisorFixture):
    async def test_rejects_overlap_and_restart_when_run_is_already_invoked(self) -> None:
        """Given an active root; When run overlaps or repeats; Then reject another stream."""
        supervisor = self.supervisor()
        running = self.start(supervisor)
        await asyncio.wait_for(self.iterator.idle.wait(), 5)

        with self.assertRaises(ValueConstraintError):
            await supervisor.run()
        supervisor.stop()
        supervisor.stop()
        await asyncio.wait_for(running, 5)
        with self.assertRaises(ValueConstraintError):
            await supervisor.run()

        self.assertEqual(len(self.source.opened), 1)
        self.assertEqual(self.iterator.close_calls, 1)

    async def test_cancels_idle_advance_when_stop_is_requested(self) -> None:
        """Given an idle stream; When stopped; Then drain advance before explicit iterator close."""
        before = asyncio.all_tasks()
        supervisor = self.supervisor()
        running = self.start(supervisor)
        await asyncio.wait_for(self.iterator.idle.wait(), 5)

        supervisor.stop()
        supervisor.stop()
        await asyncio.wait_for(running, 5)

        self.assertEqual(self.iterator.cancellations, 1)
        self.assertEqual(self.iterator.close_calls, 1)
        self.assertEqual(asyncio.all_tasks(), before)
        self.assertEqual([report.reason for report in self.reports.items
                          if report.code == "gap_risk"], ["shutdown"])

    async def test_drains_once_when_root_is_cancelled_repeatedly(self) -> None:
        """Given an advance tail; When root cancellation repeats; Then own it until drained."""
        self.iterator.steps = []
        self.iterator.drain = True
        self.iterator.late_error = RuntimeError("late advance defect")
        supervisor = self.supervisor()
        before = asyncio.all_tasks()
        diagnostics: list[str] = []
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()
        loop.set_exception_handler(
            lambda _loop, context: diagnostics.append(str(context.get("message"))),
        )
        running = self.start(supervisor)
        try:
            await asyncio.wait_for(self.iterator.idle.wait(), 5)
            running.cancel()
            await asyncio.wait_for(self.iterator.cancelled.wait(), 5)

            for _ in range(3):
                running.cancel()
                await turn()
                self.assertFalse(running.done())
                self.assertEqual(self.iterator.close_calls, 0)
            self.iterator.release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(running, 5)
            await turn()
        finally:
            self.iterator.release.set()
            loop.set_exception_handler(previous)

        self.assertEqual(self.iterator.cancellations, 1)
        self.assertEqual(self.iterator.close_calls, 1)
        self.assertEqual(asyncio.all_tasks(), before)
        self.assertEqual(diagnostics, [])

    async def test_keeps_cleanup_owned_when_cancelled_during_close(self) -> None:
        """Given a blocked close; When cancellation repeats; Then drain its physical tail."""
        self.iterator.close_release.clear()
        supervisor = self.supervisor()
        running = self.start(supervisor)
        await asyncio.wait_for(self.iterator.idle.wait(), 5)
        supervisor.stop()
        await asyncio.wait_for(self.iterator.close_entered.wait(), 5)

        for _ in range(3):
            running.cancel()
            await turn()
            self.assertFalse(running.done())
        self.iterator.close_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(running, 5)

        self.assertTrue(self.iterator.closed)
        self.assertEqual(self.iterator.close_calls, 1)

    async def test_commits_admitted_result_when_stop_follows_completed_advance(self) -> None:
        """Given a returned batch; When stop wins the wake race; Then commit that batch."""
        supervisor = self.supervisor()
        self.stop_after_result(supervisor)

        await asyncio.wait_for(supervisor.run(), 5)

        self.assertEqual(self.iterator.calls, 1)
        self.assertEqual(len(await self.inbox.list_due_events(self.now, 10)), 1)
        self.assertEqual(self.notifications, ["committed"])
        self.assertTrue(self.iterator.closed)

    async def test_wakes_backoff_when_stop_is_requested(self) -> None:
        """Given an EOF backoff; When stopped; Then wake the supplied wait immediately."""
        self.iterator.steps = []
        self.iterator.release.set()
        supervisor = self.supervisor()
        running = self.start(supervisor)
        await asyncio.wait_for(self.wait.entered.wait(), 5)

        supervisor.stop()
        await asyncio.wait_for(running, 5)

        self.assertEqual(self.wait.delays, [1])
        self.assertEqual(len(self.source.opened), 1)

    async def test_wakes_native_backoff_when_stop_is_requested(self) -> None:
        """Given the native stop wait; When disconnect reporting stops it; Then do not sleep."""
        self.iterator.steps = [StopAsyncIteration()]
        supervisor = self.supervisor(native_wait=True)
        self.reports.on_emit = lambda report: (
            supervisor.stop() if report.code == "reconnect_scheduled" else None
        )

        await asyncio.wait_for(supervisor.run(), 5)

        self.assertEqual(len(self.source.opened), 1)
        self.assertTrue(self.iterator.closed)
