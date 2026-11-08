import asyncio
from dataclasses import replace

from relay_engine.application.ws_supervisor import WebSocketSupervisor
from relay_engine.contracts.streaming import StreamReport
from relay_engine.domain.streaming import StreamPolicy
from tests.application.source_runner_fixture import ControlledPollingInbox
from tests.application.ws_supervisor_fixture import WsSupervisorFixture, batch


class WsSupervisorPressureTests(WsSupervisorFixture):
    async def test_reports_transitions_when_initial_pressure_escalates_then_resumes(self) -> None:
        """Given initial pressure; When hard/soft/resume change; Then warn once per episode."""
        repository = ControlledPollingInbox(self.inbox)
        repository.backlog = 10
        levels = iter((10, 20, 20, 10, 9))
        supervisor = self.supervisor(repository=repository)

        def advance() -> bool:
            repository.backlog = next(levels)
            self.assertEqual(self.source.opened, [])
            return True

        self.wait.on_wait = advance
        running = self.start(supervisor)

        await asyncio.wait_for(self.iterator.idle.wait(), 5)
        supervisor.stop()
        await asyncio.wait_for(running, 5)

        self.assertEqual(self.reports.items[:5], [
            StreamReport("feed", "backlog_soft", backlog=10),
            StreamReport("feed", "gap_risk", "backpressure"),
            StreamReport("feed", "backlog_hard", backlog=20),
            StreamReport("feed", "backlog_soft", backlog=10),
            StreamReport("feed", "backlog_resumed", backlog=9),
        ])
        self.assertEqual(sum(report.reason == "backpressure" for report in self.reports.items), 1)

    async def test_closes_active_stream_when_durable_backlog_reaches_soft_limit(self) -> None:
        """Given nine events; When an admitted batch reaches soft; Then close before wait."""
        for index in range(9):
            await self.inbox.commit_batch(self.commit(batch(str(index))))
        supervisor = self.supervisor()
        running = self.start(supervisor)

        await asyncio.wait_for(self.wait.entered.wait(), 5)

        self.assertTrue(self.iterator.closed)
        self.assertEqual(self.iterator.calls, 1)
        self.assertEqual(await self.inbox.count_backlog(), 10)
        self.assertEqual(self.notifications, ["committed"])
        supervisor.stop()
        await asyncio.wait_for(running, 5)
        self.assertEqual(len(self.source.opened), 1)
        self.assertEqual([report.code for report in self.reports.items],
                         ["stream_ok", "backlog_soft", "gap_risk"])

    async def test_resumes_from_storage_when_workers_drain_initial_hard_backlog(self) -> None:
        """Given twenty events; When routing drains them; Then resume stream admission."""
        for index in range(20):
            await self.inbox.commit_batch(self.commit(batch(str(index))))

        async def drain(seconds: float, stopped: asyncio.Event) -> None:
            self.assertEqual(self.source.opened, [])
            for event in await self.inbox.list_due_events(self.now, 100):
                await self.inbox.complete_routing(event.id, ())

        supervisor = WebSocketSupervisor(
            self.source, self.inbox, self.binding, backlog_soft_limit=10, backlog_hard_limit=20,
            on_committed=self.notify, reporter=self.reports, jitter=lambda: 1.0, wait=drain,
        )
        self.supervisors.append(supervisor)
        running = self.start(supervisor)

        await asyncio.wait_for(self.iterator.idle.wait(), 5)
        supervisor.stop()
        await asyncio.wait_for(running, 5)

        self.assertEqual(self.reports.items[:3], [
            StreamReport("feed", "backlog_hard", backlog=20),
            StreamReport("feed", "gap_risk", "backpressure"),
            StreamReport("feed", "backlog_resumed", backlog=0),
        ])

    async def test_omits_gap_warning_when_checkpoint_replay_pauses(self) -> None:
        """Given a replayable Source; When initial pressure stops it; Then report no loss risk."""
        repository = ControlledPollingInbox(self.inbox)
        repository.backlog = 10
        supervisor = self.supervisor(
            repository=repository, binding=replace(self.binding, policy=StreamPolicy("checkpoint")),
        )
        running = self.start(supervisor)

        await asyncio.wait_for(self.wait.entered.wait(), 5)
        supervisor.stop()
        await asyncio.wait_for(running, 5)

        self.assertEqual(self.reports.items, [StreamReport("feed", "backlog_soft", backlog=10)])
